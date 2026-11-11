import base64
import datetime
import hashlib
import json
import logging
import math
import re
import textwrap
from typing import Literal

from langchain.tools import tool
from matplotlib.dates import AutoDateLocator, ConciseDateFormatter
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import StrMethodFormatter

from stat_assistant.constants import (
    LOG_TOOL_CALLS,
    PLOT_MAX_BARS,
    PLOT_MAX_SCATTER_SERIES,
    PLOT_MAX_SERIES,
    PLOT_RETURN_IMAGE,
    PLOTS_DIR,
)
from stat_assistant.tools.eurostat.data import _DATASETS
from stat_assistant.tools.eurostat.dimensions import TIME_DIMENSION
from stat_assistant.tools.eurostat.filters import (
    DimensionFilter,
    filters_by_dimension,
    format_filters,
)

logger = logging.getLogger("eurostat/plot.py")

# Colours are assigned in this fixed order, which keeps neighbouring series distinguishable with colour blindness
SERIES_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
# A different marker per series, so series can also be told apart without colour (e.g. in greyscale)
SERIES_MARKERS = ["o", "s", "^", "D", "v", "P", "X", "p"]
SURFACE_COLOR = "#fcfcfb"
TEXT_COLOR = "#0b0b0b"
SECONDARY_TEXT_COLOR = "#52514e"
GRID_COLOR = "#e4e3df"

NON_DIMENSION_COLUMNS = ["OBS_VALUE", "OBS_FLAG", "CONF_STATUS"]
UNIT_DIMENSION = "unit"
FREQUENCY_DIMENSION = "freq"
MAX_LABEL_LENGTH = 40
# Short enough to leave room for the source on the same line
SUBTITLE_WIDTH = 85
# With more points than this, markers on a line would merge into a thick band
MAX_POINTS_WITH_MARKERS = 40
# Tick labels are rotated if they wouldn't fit side by side under a chart. Each label gets an equal share of the
# width, so what has to fit is the longest label times the number of labels, in characters
MAX_CHARACTERS_WITHOUT_ROTATION = 90
# The share of the space for each x value that its group of bars fills; the rest separates it from the next group
BAR_GROUP_WIDTH = 0.8
# The outline in the background colour that keeps neighbouring bars visibly apart
BAR_EDGE_WIDTH = 0.8
# Marks a bar as a break in series, on the chart and in its legend
BREAK_HATCH = "///"


def _filter_table(table, filters):
    """Keep the rows matching filters, or return an error message for the agent."""
    filtered = table
    for dimension, requested in filters.items():
        if dimension not in table.columns or dimension in NON_DIMENSION_COLUMNS:
            return None, f"This data has no dimension {dimension!r}. Its dimensions are: {', '.join(_dimensions(table))}."
        if isinstance(requested, str):
            requested = [requested]
        codes_by_lower = {code.lower(): code for code in table[dimension].unique()}
        unknown = [code for code in requested if code.strip().lower() not in codes_by_lower]
        if unknown:
            return None, (
                f"{dimension!r} has no value(s) {', '.join(map(repr, unknown))} in this data. "
                f"It has: {', '.join(codes_by_lower.values())}."
            )
        codes = [codes_by_lower[code.strip().lower()] for code in requested]
        filtered = filtered[filtered[dimension].isin(codes)]
    return filtered, None


def _dimensions(table):
    return [column for column in table.columns if column not in NON_DIMENSION_COLUMNS]


def _several_values_message(table, x_dimension, series_by):
    """An error message if a dimension other than x_dimension and series_by has several values, otherwise None.

    Such a chart would have several values for the same point, e.g. two units for the same country and year.
    """
    lines = []
    example = {}
    for dimension in _dimensions(table):
        if dimension in (x_dimension, series_by):
            continue
        codes = list(table[dimension].unique())
        if len(codes) > 1:
            lines.append(f"  * {dimension}: {len(codes)} values -- examples: {', '.join(codes[:5])}")
            example[dimension] = [codes[0]]
    if not lines:
        return None
    return "\n".join(
        [
            "Each point on the chart must have one value, but these dimensions still have several:",
            *lines,
            f"Choose one value of each, e.g. filters={format_filters(example)}, or use one of them as series_by.",
        ]
    )


def _ordered_codes(table, dimension, table_structure):
    """The codes present in the data, in the dataset's own order (the data's order is alphabetical: Y1, Y10, Y2)."""
    present = set(table[dimension])
    ordered = [code for code in table_structure["dimensions"][dimension]["values"] if code in present]
    return ordered + sorted(present - set(ordered))


def _label(table_structure, dimension, code):
    """The readable label of a code, short enough for an axis or a legend."""
    label = table_structure["dimensions"][dimension]["values"].get(code) or code
    if len(label) <= MAX_LABEL_LENGTH:
        return label
    # A long parenthesis is usually detail, e.g. the member countries in "Euro area (EA11-1999, EA12-2001, ...)"
    without_parenthesis = label.split(" (")[0]
    if len(without_parenthesis) <= MAX_LABEL_LENGTH:
        return without_parenthesis
    return label[: MAX_LABEL_LENGTH - 1] + "…"


def _period_start(period):
    """The date a time period starts on, or None if it isn't a date (e.g. 9999, Eurostat's long-term average)."""
    if match := re.fullmatch(r"(\d{4})", period):
        year = int(match[1])
        return datetime.datetime(year, 1, 1) if year < 9999 else None
    if match := re.fullmatch(r"(\d{4})-S([12])", period):
        return datetime.datetime(int(match[1]), 6 * int(match[2]) - 5, 1)
    if match := re.fullmatch(r"(\d{4})-Q([1-4])", period):
        return datetime.datetime(int(match[1]), 3 * int(match[2]) - 2, 1)
    if match := re.fullmatch(r"(\d{4})-W(\d{2})", period):
        week_start = datetime.date.fromisocalendar(int(match[1]), int(match[2]), 1)
        return datetime.datetime(week_start.year, week_start.month, week_start.day)
    if match := re.fullmatch(r"(\d{4})-(\d{2})", period):
        return datetime.datetime(int(match[1]), int(match[2]), 1)
    if match := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", period):
        return datetime.datetime(int(match[1]), int(match[2]), int(match[3]))
    return None


def _break_flags(table_structure):
    return {flag for flag, meaning in table_structure["flags"].items() if meaning and "break" in meaning.lower()}


def _series(table, series_by, table_structure):
    """Each series on the chart as (code or None, its part of the table).

    Without series_by, the whole table is one series.
    """
    if series_by is None:
        return [(None, table)]
    codes = _ordered_codes(table, series_by, table_structure)
    return [(code, table[table[series_by] == code]) for code in codes]


def _draw_points(ax, table, x_dimension, series_by, table_structure, kind):
    """Draw a line or scatter chart and label its x axis.

    Returns its legend entries, and whether any point is marked as a break in series.
    """
    x_codes = _ordered_codes(table, x_dimension, table_structure)
    series = _series(table, series_by, table_structure)
    break_flags = _break_flags(table_structure)
    positions = list(range(len(x_codes)))
    use_dates = False
    if x_dimension == TIME_DIMENSION:
        dates = [_period_start(code) for code in x_codes]
        if all(dates):
            use_dates = True
            positions = dates
    any_break = False
    legend_handles = []
    for index, (series_code, series_table) in enumerate(series):
        # A period with no value becomes NaN, which leaves a gap in the line rather than joining across it
        values_by_code = dict(zip(series_table[x_dimension], series_table["OBS_VALUE"]))
        values = [values_by_code.get(code, math.nan) for code in x_codes]
        color = SERIES_COLORS[index]
        marker = SERIES_MARKERS[index]
        if kind == "scatter":
            ax.plot(positions, values, linestyle="none", color=color, marker=marker, markersize=7,
                    markeredgecolor=SURFACE_COLOR, markeredgewidth=0.8)
        else:
            show_markers = len(x_codes) <= MAX_POINTS_WITH_MARKERS
            ax.plot(positions, values, color=color, linewidth=1.5, solid_capstyle="round", solid_joinstyle="round",
                    marker=marker if show_markers else None, markersize=6, markeredgecolor=SURFACE_COLOR,
                    markeredgewidth=0.8)
        flags_by_code = dict(zip(series_table[x_dimension], series_table["OBS_FLAG"]))
        break_positions = [p for p, code in zip(positions, x_codes) if flags_by_code.get(code) in break_flags]
        break_values = [values_by_code[code] for code in x_codes if flags_by_code.get(code) in break_flags]
        if break_positions:
            any_break = True
            ax.plot(break_positions, break_values, linestyle="none", marker=marker, markersize=9,
                    markerfacecolor=SURFACE_COLOR, markeredgecolor=color, markeredgewidth=1.5)
        if series_by is not None:  # the title and subtitle name a single series
            legend_handles.append(Line2D([], [], color=color, marker=marker, markersize=6,
                                         linestyle="none" if kind == "scatter" else "-",
                                         label=_label(table_structure, series_by, series_code)))
    if any_break:
        legend_handles.append(Line2D([], [], linestyle="none", marker="o", markersize=8, markerfacecolor=SURFACE_COLOR,
                                     markeredgecolor=SECONDARY_TEXT_COLOR, markeredgewidth=1.5,
                                     label="Break in series"))
    if use_dates:
        locator = AutoDateLocator()
        ax.xaxis.set_major_locator(locator)
        ax.xaxis.set_major_formatter(ConciseDateFormatter(locator))
    else:
        # Every category gets a label, because an unlabelled one couldn't be identified
        x_labels = [_label(table_structure, x_dimension, code) for code in x_codes]
        ax.set_xticks(positions, x_labels)
        _rotate_long_labels(ax, x_labels)
    return legend_handles, any_break


def _draw_bars(ax, table, x_dimension, series_by, table_structure):
    """Draw a bar chart with a group of bars per x value and label its x axis.

    Returns its legend entries, and whether any bar is marked as a break in series.
    """
    x_codes = _ordered_codes(table, x_dimension, table_structure)
    series = _series(table, series_by, table_structure)
    break_flags = _break_flags(table_structure)
    any_break = False
    legend_handles = []
    thickness = BAR_GROUP_WIDTH / len(series)
    positions = list(range(len(x_codes)))
    for index, (series_code, series_table) in enumerate(series):
        values_by_code = dict(zip(series_table[x_dimension], series_table["OBS_VALUE"]))
        flags_by_code = dict(zip(series_table[x_dimension], series_table["OBS_FLAG"]))
        for position, code in zip(positions, x_codes):
            value = values_by_code.get(code, math.nan)
            if math.isnan(value):
                continue
            # Centre of this bar: from the left edge of the group, past the earlier bars, plus half of this one
            offset = position - BAR_GROUP_WIDTH / 2 + thickness * (index + 0.5)
            is_break = flags_by_code.get(code) in break_flags
            any_break = any_break or is_break
            ax.bar(offset, value, width=thickness, color=SERIES_COLORS[index], edgecolor=SURFACE_COLOR,
                   linewidth=BAR_EDGE_WIDTH, hatch=BREAK_HATCH if is_break else None)
        if series_by is not None:  # the title and subtitle name a single series
            legend_handles.append(Patch(color=SERIES_COLORS[index],
                                        label=_label(table_structure, series_by, series_code)))
    if any_break:
        legend_handles.append(Patch(facecolor=SURFACE_COLOR, edgecolor=SECONDARY_TEXT_COLOR, hatch=BREAK_HATCH,
                                    label="Break in series"))
    # Every category gets a label, because an unlabelled one couldn't be identified
    x_labels = [_label(table_structure, x_dimension, code) for code in x_codes]
    ax.set_xticks(positions, x_labels)
    _rotate_long_labels(ax, x_labels)
    return legend_handles, any_break


def _rotate_long_labels(ax, labels):
    """Rotate the x axis labels if they wouldn't fit side by side."""
    if max(len(label) for label in labels) * len(labels) > MAX_CHARACTERS_WITHOUT_ROTATION:
        ax.tick_params(axis="x", rotation=45)
        for tick_label in ax.get_xticklabels():
            tick_label.set_horizontalalignment("right")
            tick_label.set_rotation_mode("anchor")


def _subtitle_and_unit(table, x_dimension, series_by, table_structure):
    """What the fixed dimensions say about the whole chart (e.g. the country), and the unit for the y axis."""
    parts = []
    unit = None
    for dimension in _dimensions(table):
        if dimension in (x_dimension, series_by, FREQUENCY_DIMENSION):
            continue
        codes = table[dimension].unique()
        # The tool refuses such a chart before drawing it, so this would be a bug rather than a bad request
        if len(codes) > 1:
            raise ValueError(f"{dimension!r} should have one value on this chart, but has {len(codes)}")
        code = codes[0]
        if dimension == UNIT_DIMENSION:
            unit = table_structure["dimensions"][dimension]["values"].get(code)
        else:
            parts.append(_label(table_structure, dimension, code))
    return " · ".join(parts), unit


def _draw_chart(table, kind, x_dimension, series_by, title, y_label, entry, path):
    """Draw the chart and save it to path. Returns whether any point is marked as a break in series."""
    table_structure = entry["table_structure"]
    subtitle, unit = _subtitle_and_unit(table, x_dimension, series_by, table_structure)
    if y_label is None:
        y_label = unit

    # Figure rather than pyplot: pyplot's global state isn't safe in the threads tools run in, and in a
    # notebook it would also display the chart a second time
    figure = Figure(figsize=(9, 5.5), layout="constrained", facecolor=SURFACE_COLOR)
    ax = figure.add_subplot(facecolor=SURFACE_COLOR)

    if kind == "bar":
        legend_handles, any_break = _draw_bars(ax, table, x_dimension, series_by, table_structure)
    else:
        legend_handles, any_break = _draw_points(ax, table, x_dimension, series_by, table_structure, kind)

    if table["OBS_VALUE"].abs().max() >= 1000:
        ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    if table["OBS_VALUE"].min() < 0:
        ax.axhline(0, color=SECONDARY_TEXT_COLOR, linewidth=0.8)
    ax.grid(axis="y", color=GRID_COLOR, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(GRID_COLOR)
    ax.tick_params(colors=SECONDARY_TEXT_COLOR, labelsize=9)
    if y_label:
        ax.set_ylabel(textwrap.fill(y_label, 50), color=SECONDARY_TEXT_COLOR, fontsize=9)

    figure.suptitle(textwrap.fill(title or table_structure["title"], 75), x=0.01, ha="left", color=TEXT_COLOR,
                    fontsize=13, fontweight="bold")
    ax.set_title(textwrap.fill(subtitle, SUBTITLE_WIDTH), loc="left", color=SECONDARY_TEXT_COLOR, fontsize=9)
    # In the top corner because the layout keeps titles clear of everything else, but not free text at the bottom,
    # which it would let the legend overlap
    ax.set_title(f"Source: Eurostat, {entry['code']}", loc="right", color=SECONDARY_TEXT_COLOR, fontsize=8)
    if legend_handles:
        figure.legend(handles=legend_handles, loc="outside lower left", ncols=min(len(legend_handles), 3),
                      frameon=False, fontsize=9, labelcolor=TEXT_COLOR)

    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=150)
    return any_break


def _count_values(count):
    return "1 value" if count == 1 else f"{count} values"


def _description(table, kind, x_dimension, series_by, entry, path, any_break):
    """The chart in words, with the actual figures it shows, so the agent can talk about it accurately."""
    table_structure = entry["table_structure"]
    x_codes = _ordered_codes(table, x_dimension, table_structure)
    lines = [
        f"{kind.capitalize()} chart saved to {path}",
        f"x axis: {x_dimension}, {x_codes[0]} to {x_codes[-1]} ({_count_values(len(x_codes))})",
    ]
    series_labels = table_structure["dimensions"][series_by]["values"] if series_by else {}
    for code, series_table in _series(table, series_by, table_structure):
        if code is None:
            name = "The series"
        elif series_labels.get(code):
            name = f"{code} ({series_labels[code]})"
        else:
            name = code  # no label to add, as with time periods
        order = [x_code for x_code in x_codes if x_code in set(series_table[x_dimension])]
        values = dict(zip(series_table[x_dimension], series_table["OBS_VALUE"]))
        lines.append(
            f"{name}: {_count_values(len(series_table))}; "
            f"first {values[order[0]]:,} ({order[0]}), last {values[order[-1]]:,} ({order[-1]}), "
            f"lowest {series_table['OBS_VALUE'].min():,}, highest {series_table['OBS_VALUE'].max():,}"
        )
    flags = table["OBS_FLAG"][table["OBS_FLAG"] != ""].value_counts()
    for flag, count in flags.items():
        lines.append(f"Values flagged {flag!r} ({table_structure['flags'].get(flag)}): {count}")
    if any_break:
        lines.append("Breaks in series are marked with a hollow marker (or a hatched bar).")
    return "\n".join(lines)


@tool
def plot_eurostat_data(
    handle: str,
    kind: Literal["line", "bar", "scatter"] = "line",
    x_dimension: str = TIME_DIMENSION,
    series_by: str | None = None,
    filters: list[DimensionFilter] | None = None,
    title: str | None = None,
    y_label: str | None = None,
) -> list | str:
    """Draw a chart of data fetched with fetch_eurostat_data and save it as a PNG image.

    Every dimension other than x_dimension and series_by must have a single value on the chart. If the fetched data has
    several values for such a dimension, use filters to choose one. For example, with GDP data that has several
    countries, years, units ("unit") and national accounts items ("na_item"):
    - To compare countries over time: x_dimension="TIME_PERIOD", series_by="geo",
      filters=[{"dimension": "unit", "codes": ["CP_MEUR"]}, {"dimension": "na_item", "codes": ["B1GQ"]}].
    - To compare countries in one year: kind="bar", x_dimension="geo", and the same filters plus
      {"dimension": "TIME_PERIOD", "codes": ["2024"]}.

    Args:
        handle: The handle returned by fetch_eurostat_data, e.g. "ds_1".
        kind: "line" (usually for change over time), "bar" (comparing values) or "scatter" (points without a
            connecting line).
        x_dimension: The dimension for the x axis, e.g. "TIME_PERIOD", "geo" or "age".
        series_by: The dimension with one line, set of bars or set of points per value, e.g. "geo". Leave it out
            for a single series. Line and bar charts can have up to 8 series, scatter charts up to 3.
        filters: Codes to keep for some dimensions of the fetched data, one item per dimension, e.g.
            [{"dimension": "unit", "codes": ["CP_MEUR"]}] or [{"dimension": "TIME_PERIOD", "codes": ["2024"]}].
        title: The chart title. Defaults to the dataset's title.
        y_label: The label of the y axis. Defaults to the name of the code in the "unit" dimension, e.g. "Current
            prices, million euro". If the data has no "unit" dimension, the axis has no label unless you set one.

    Returns:
        A description of the chart: where it was saved, its x axis, each series' first, last, lowest and highest
        values, and the flags present. The chart image is included too. Values flagged as a break in series are
        marked on the chart. If the chart can't be drawn, a message explains how to fix the request instead.
    """
    if LOG_TOOL_CALLS:
        logger.info(
            f"Called plot_eurostat_data with handle = {handle}, kind = {kind}, x_dimension = {x_dimension}, "
            f"series_by = {series_by}, filters = {filters}, title = {title}, y_label = {y_label}"
        )

    entry = _DATASETS.get(handle)
    if entry is None:
        available = ", ".join(_DATASETS) or "none yet"
        return f"No fetched data has the handle {handle!r} (available: {available}). Use a handle returned by fetch_eurostat_data."
    if kind not in ("line", "bar", "scatter"):
        return f"Unknown chart kind {kind!r}. Use 'line', 'bar' or 'scatter'."

    filters = filters_by_dimension(filters)
    table, error = _filter_table(entry["table"], filters)
    if error:
        return error
    table = table[table["OBS_VALUE"].notna()]
    if table.empty:
        return "None of the fetched rows with values match these filters, so there is nothing to plot."

    dimensions = _dimensions(table)
    for name, dimension in (("x_dimension", x_dimension), ("series_by", series_by)):
        if dimension is not None and dimension not in dimensions:
            return f"{name}={dimension!r} isn't a dimension of this data. Its dimensions are: {', '.join(dimensions)}."
    if x_dimension == series_by:
        return f"x_dimension and series_by can't both be {x_dimension!r}."
    error = _several_values_message(table, x_dimension, series_by)
    if error:
        return error
    # Values in different units can't share one axis: the scale of the largest would flatten the others
    if UNIT_DIMENSION in (x_dimension, series_by) and table[UNIT_DIMENSION].nunique() > 1:
        units = list(table[UNIT_DIMENSION].unique())
        example = format_filters({UNIT_DIMENSION: [units[0]]})
        return (
            f"The values are in {len(units)} different units, which can't share an axis. "
            f"Choose one with filters, e.g. filters={example}, and make a separate chart for each."
        )

    series_count = table[series_by].nunique() if series_by else 1
    max_series = PLOT_MAX_SCATTER_SERIES if kind == "scatter" else PLOT_MAX_SERIES
    if series_count > max_series:
        return f"{series_count} series are too many for a {kind} chart (the limit is {max_series}). Keep fewer values of {series_by!r} with filters, or make separate charts."
    bar_count = table[x_dimension].nunique() * series_count
    if kind == "bar" and bar_count > PLOT_MAX_BARS:
        return f"{bar_count} bars are too many to be legible (the limit is {PLOT_MAX_BARS}). Use filters to keep fewer values, or use kind='line'."

    request = json.dumps([entry["source"], kind, x_dimension, series_by, filters, title, y_label], sort_keys=True)
    path = PLOTS_DIR / f"{entry['code']}_{kind}_{hashlib.sha256(request.encode()).hexdigest()[:16]}.png"
    any_break = _draw_chart(table, kind, x_dimension, series_by, title, y_label, entry, path)
    description = _description(table, kind, x_dimension, series_by, entry, path, any_break)

    if not PLOT_RETURN_IMAGE:
        return description
    image = base64.b64encode(path.read_bytes()).decode("ascii")
    return [{"type": "text", "text": description}, {"type": "image", "base64": image, "mime_type": "image/png"}]
