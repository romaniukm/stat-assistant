import hashlib
import itertools
import logging
import math
import re
import urllib.error
import urllib.parse

import pandas as pd
from langchain.tools import tool

from stat_assistant.constants import (
    EUROSTAT_DATA_CACHE_DIR,
    EUROSTAT_DATA_CACHE_MAX_AGE_SECONDS,
    EUROSTAT_FETCH_FLAGGED_VALUES_LISTED,
    EUROSTAT_FETCH_MAX_ROWS,
    EUROSTAT_FETCH_PREVIEW_ROWS,
    EUROSTAT_SDMX_API_URL,
    LOG_TOOL_CALLS,
)
from stat_assistant.tools.eurostat._cache import ensure_cached
from stat_assistant.tools.eurostat.dimensions import (
    CODE_PATTERN,
    TIME_DIMENSION,
    _get_table_structure,
)
from stat_assistant.tools.eurostat.filters import (
    DimensionFilter,
    filters_by_dimension,
    format_filters,
)

logger = logging.getLogger("eurostat/data.py")

# Fetched tables by handle ("ds_1", ...), for the plot tool; they only live as long as the Python session
_DATASETS = {}
_handles_by_url = {}
_handle_numbers = itertools.count(1)

# Columns of Eurostat's SDMX-CSV 2.0 files that only repeat the dataset's identity
CSV_IDENTITY_COLUMNS = ["STRUCTURE", "STRUCTURE_ID"]
# Sample codes shown for each dimension when a request has to be narrowed down
SAMPLE_CODES_IN_ERRORS = 3


def _resolve_filters(code, dimensions, filters):
    """Map each filter to the dataset's own spelling of its codes, or return an error message for the agent."""
    resolved = {}
    for dimension, requested in filters.items():
        if dimension == TIME_DIMENSION:
            return None, f"Don't filter {TIME_DIMENSION} in filters; use start_period and end_period instead."
        if dimension not in dimensions:
            return None, f"{code!r} has no dimension {dimension!r}. Its dimensions are: {', '.join(dimensions)}."
        if isinstance(requested, str):
            requested = [requested]
        if not requested:
            return None, f"The filter for {dimension!r} lists no values; leave it out to get all of them."
        # Eurostat matches codes case-insensitively; keep the dataset's own spelling so the result reads consistently
        codes_by_lower = {value.lower(): value for value in dimensions[dimension]["values"]}
        unknown = [value for value in requested if value.strip().lower() not in codes_by_lower]
        if unknown:
            return None, (
                f"{dimension!r} in {code!r} has no value(s) {', '.join(map(repr, unknown))}. Find valid codes with "
                f"describe_eurostat_dimensions(code={code!r}, dimension={dimension!r}, search=...)."
            )
        # Sorted, so the same codes in any order map to the same URL (and so the same cache file and handle)
        resolved[dimension] = sorted({codes_by_lower[value.strip().lower()] for value in requested})
    return resolved, None


def _in_period_range(period: str, start_period: str | None, end_period: str | None) -> bool:
    """Whether period is within the bounds, which may be coarser: e.g. "2024-Q3" is within end_period="2024"."""
    after_start = not start_period or period[: len(start_period)] >= start_period
    before_end = not end_period or period[: len(end_period)] <= end_period
    return after_start and before_end


def _value_counts(dimensions, filters, periods):
    """How many values of each dimension the request covers; their product bounds the number of rows."""
    counts = {}
    for dimension, values in dimensions.items():
        if dimension == TIME_DIMENSION:
            counts[dimension] = len(periods)
        elif dimension in filters:
            counts[dimension] = len(filters[dimension])
        else:
            counts[dimension] = len(values["values"])
    return counts


def _too_big_message(code, dimensions, filters, counts, periods, max_rows):
    lines = [
        (
            f"Request too large for {code!r}: up to {max_rows:,} rows (the limit is {EUROSTAT_FETCH_MAX_ROWS:,}). "
            "Narrow it down; the dimensions with the most values not yet filtered are:"
        )
    ]
    unfiltered = [dim for dim in dimensions if dim not in filters and dim != TIME_DIMENSION and counts[dim] > 1]
    unfiltered.sort(key=counts.get, reverse=True)
    for dimension in unfiltered:
        samples = list(dimensions[dimension]["values"].items())[:SAMPLE_CODES_IN_ERRORS]
        examples = ", ".join(f"{value} ({label})" for value, label in samples)
        lines.append(f"  * {dimension} ({counts[dimension]} values), e.g. {examples}")
    if len(periods) > 1:
        lines.append(f"  * {TIME_DIMENSION} ({len(periods)} periods, {periods[0]} to {periods[-1]}); use start_period/end_period")
    if unfiltered:
        example = {dim: [next(iter(dimensions[dim]["values"]))] for dim in unfiltered[:2]}
        lines.append(f"For example, add filters={format_filters(example)}.")
    return "\n".join(lines)


def _build_url(code, dimensions, filters, start_period, end_period):
    # Filters go in the dataset's dimension order, so the same request always maps to the same cache file
    params = {f"c[{dim}]": ",".join(filters[dim]) for dim in dimensions if dim in filters}
    bounds = [f"ge:{start_period}"] if start_period else []
    bounds += [f"le:{end_period}"] if end_period else []
    if bounds:
        params[f"c[{TIME_DIMENSION}]"] = "+".join(bounds)
    params.update(format="csvdata", formatVersion="2.0")
    return f"{EUROSTAT_SDMX_API_URL}/data/dataflow/ESTAT/{code}/1.0?{urllib.parse.urlencode(params)}"


def _eurostat_error(e):
    """The explanation in one of Eurostat's error responses, e.g. "INVALID_QUERY_DIMENSION_VALUE: ..."."""
    body = e.read().decode("utf-8", "replace")
    fault = re.search(r"<faultstring>(.*?)</faultstring>", body, re.DOTALL)
    return fault.group(1).strip() if fault else body[:300]


def _read_table(path):
    # Codes are kept as text: without keep_default_na, pandas would read Namibia's geo code "NA" as missing
    table = pd.read_csv(path, dtype=str, keep_default_na=False)
    table = table.drop(columns=[col for col in CSV_IDENTITY_COLUMNS if col in table.columns])
    if "CONF_STATUS" in table.columns and not table["CONF_STATUS"].any():
        table = table.drop(columns="CONF_STATUS")
    table["OBS_VALUE"] = pd.to_numeric(table["OBS_VALUE"], errors="coerce")
    return table


def _register(url, entry):
    handle = _handles_by_url.get(url)
    if handle is None:
        handle = f"ds_{next(_handle_numbers)}"
        _handles_by_url[url] = handle
    _DATASETS[handle] = entry
    return handle


def _preview(table):
    """The first rows, in Eurostat's order (each series together, oldest to newest), and a note on what is
    left out (None if nothing is)."""
    if len(table) <= EUROSTAT_FETCH_PREVIEW_ROWS:
        return table, None
    note = (
        f"The preview only shows the first {EUROSTAT_FETCH_PREVIEW_ROWS} of {len(table)} rows. Values not in "
        "the preview must not be stated; fetch them with start_period/end_period or narrower filters."
    )
    return table.head(EUROSTAT_FETCH_PREVIEW_ROWS), note


def _value_name(row, varying):
    """A short name for one value of the table, e.g. "DE 2023": the codes of the varying dimensions, then the period."""
    parts = [str(row[dimension]) for dimension in varying]
    parts.append(str(row[TIME_DIMENSION]))
    return " ".join(parts)


def _summary(handle, code, table_structure, table, url):
    dimensions = table_structure["dimensions"]
    fixed, varying = {}, {}
    for dimension in dimensions:
        if dimension == TIME_DIMENSION:
            continue
        labels = dimensions[dimension]["values"]
        codes = list(dict.fromkeys(table[dimension]))
        if len(codes) == 1:
            fixed[dimension] = {"code": codes[0], "label": labels.get(codes[0])}
        else:
            varying[dimension] = {value: labels.get(value) for value in codes}
    periods = sorted(table[TIME_DIMENSION].unique())

    flags = {}
    for flag, count in table["OBS_FLAG"][table["OBS_FLAG"] != ""].value_counts().items():
        flags[flag] = {"meaning": table_structure["flags"].get(flag), "count": int(count)}
        # Which values have the flag, so the agent doesn't have to work it out from the preview (or guess, when
        # the preview leaves rows out)
        flagged_rows = table[table["OBS_FLAG"] == flag]
        listed_rows = flagged_rows.head(EUROSTAT_FETCH_FLAGGED_VALUES_LISTED)
        names = [_value_name(row, varying) for _, row in listed_rows.iterrows()]
        flags[flag]["values"] = names
        if count > len(names):
            flags[flag]["values_not_listed"] = int(count - len(names))

    columns = [*varying, TIME_DIMENSION, "OBS_VALUE", "OBS_FLAG"]
    preview, preview_note = _preview(table)
    # Missing values are NaN in pandas, but NaN isn't valid JSON, so they have to become None (null).
    # A float column such as OBS_VALUE can't hold None: where() would just store NaN again. Converting
    # the columns to object first lets them hold any Python value, so the None stays.
    preview = preview[columns].astype(object)
    preview = preview.where(preview.notna(), None)

    result = {
        "handle": handle,
        "code": code,
        "title": table_structure["title"],
        "rows": len(table),
        "time_range": {"first": periods[0], "last": periods[-1], "periods": len(periods)},
        "fixed_dimensions": fixed,
        "varying_dimensions": varying,
        "flags": flags,
        "preview": {"columns": columns, "rows": preview.values.tolist()},
    }
    if preview_note:
        result["rows_not_shown"] = len(table) - len(preview)
        result["preview_note"] = preview_note
    result["source"] = url
    return result


@tool
def fetch_eurostat_data(
    code: str,
    filters: list[DimensionFilter] | None = None,
    start_period: str | None = None,
    end_period: str | None = None,
) -> dict | str:
    """Download data from a Eurostat dataset or table, for just the slice that is needed, and keep it for plotting.

    Use describe_eurostat_dimensions first to find the dimensions and the codes to filter on.

    Args:
        code: The dataset/table code, as returned in the "code" field by list_eurostat_toc_contents.
        filters: Codes to keep for some dimensions, one item per dimension, e.g.
            [{"dimension": "geo", "codes": ["DE", "FR"]}, {"dimension": "unit", "codes": ["CP_MEUR"]}].
            Dimensions left out are not filtered. Filter as many dimensions as needed to keep the request small.
        start_period: The first time period to include, e.g. "2010", "2010-Q1" or "2010-01". A year also covers
            the quarters/months in it.
        end_period: The last time period to include, in the same formats.

    Returns:
        A dictionary with keys:
            * handle (e.g. "ds_1"; pass it to plot_eurostat_data to chart this data)
            * code (the dataset's code, in lower case as Eurostat uses it)
            * title (the dataset's English title)
            * rows (number of observations)
            * time_range (first, last, and number of periods)
            * fixed_dimensions (dimensions with a single value in this data, with its code and label)
            * varying_dimensions (dimensions with several values, mapping each code to its label)
            * flags (each observation flag present, e.g. "p", with its meaning, how many values have it, and
              which values they are, named by their varying dimension codes and period, e.g. "DE 2023";
              values_not_listed says how many more have it, if not all are listed. "b" marks a break in the
              time series)
            * preview (columns and the first rows of the data: varying dimensions, TIME_PERIOD, OBS_VALUE,
              OBS_FLAG; each series together, oldest to newest)
            * rows_not_shown (if the preview leaves rows out: how many)
            * preview_note (if the preview leaves rows out: a reminder that the values not shown must be
              fetched separately before they can be stated)
            * source (the URL the data came from)
        If the request is too large, invalid, or matches no data, a message explains how to fix it instead.
    """
    if LOG_TOOL_CALLS:
        logger.info(
            f"Called fetch_eurostat_data with code = {code}, filters = {filters}, "
            f"start_period = {start_period}, end_period = {end_period}"
        )

    unknown_code_msg = f"No data is published for {code!r} (unknown code). Use a code returned by list_eurostat_toc_contents."
    code = code.strip().lower()
    if not CODE_PATTERN.fullmatch(code):
        return unknown_code_msg
    try:
        table_structure = _get_table_structure(code)
    except OSError as e:  # only raised when there is no cached copy to fall back on
        return f"Could not download the structure of {code!r} from Eurostat: {e}. Try again later."
    if table_structure is None:
        return unknown_code_msg
    dimensions = table_structure["dimensions"]

    filters, error = _resolve_filters(code, dimensions, filters_by_dimension(filters))
    if error:
        return error
    start_period = start_period.strip() if start_period else None
    end_period = end_period.strip() if end_period else None
    periods = [p for p in dimensions[TIME_DIMENSION]["values"] if _in_period_range(p, start_period, end_period)]
    if not periods:
        all_periods = list(dimensions[TIME_DIMENSION]["values"])
        requested = f"from {start_period or 'the start'} to {end_period or 'the end'}"
        return f"{code!r} has no periods {requested}; it covers {all_periods[0]} to {all_periods[-1]}."
    counts = _value_counts(dimensions, filters, periods)
    max_rows = math.prod(counts.values())
    if max_rows > EUROSTAT_FETCH_MAX_ROWS:
        return _too_big_message(code, dimensions, filters, counts, periods, max_rows)

    url = _build_url(code, dimensions, filters, start_period, end_period)
    path = EUROSTAT_DATA_CACHE_DIR / f"{code}_{hashlib.sha256(url.encode()).hexdigest()[:16]}.csv"
    try:
        ensure_cached(url, path, EUROSTAT_DATA_CACHE_MAX_AGE_SECONDS)
    except urllib.error.HTTPError as e:
        return f"Eurostat rejected the request for {code!r} (HTTP {e.code}): {_eurostat_error(e)}"
    except OSError as e:  # only raised when there is no cached copy to fall back on
        return f"Could not download data for {code!r} from Eurostat: {e}. Try again later."

    table = _read_table(path)
    if table.empty:
        return f"Eurostat has no data for {code!r} matching these filters and periods (all the codes are valid)."
    # The estimate is an upper bound, so this is only a safeguard
    if len(table) > EUROSTAT_FETCH_MAX_ROWS:
        return _too_big_message(code, dimensions, filters, counts, periods, len(table))

    entry = {"code": code, "table": table, "table_structure": table_structure, "source": url}
    handle = _register(url, entry)
    return _summary(handle, code, table_structure, table, url)
