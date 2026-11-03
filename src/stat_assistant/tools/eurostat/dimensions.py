import logging
import math
import re
import urllib.error
import xml.etree.ElementTree as ET
from functools import lru_cache

from langchain.tools import tool

from stat_assistant.constants import (
    EUROSTAT_MAX_VALUES_PER_DIMENSION,
    EUROSTAT_OVERVIEW_VALUES_PER_DIMENSION,
    EUROSTAT_SDMX_API_URL,
    EUROSTAT_STRUCTURE_CACHE_DIR,
    EUROSTAT_STRUCTURE_CACHE_MAX_AGE_SECONDS,
    LOG_TOOL_CALLS,
)
from stat_assistant.constants import (
    EUROSTAT_SDMX_NS as NS,
)
from stat_assistant.tools.eurostat._cache import ensure_cached

logger = logging.getLogger("eurostat/dimensions.py")

XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
TIME_DIMENSION = "TIME_PERIOD"
# e.g. "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=ESTAT:FREQ(3.9)" -> "FREQ"
CODELIST_URN = re.compile(r"Codelist=[^:]+:([^(]+)\(")
# Every code in the TOC matches this; it also keeps codes safe to use in URLs and file names
CODE_PATTERN = re.compile(r"[a-z0-9_]+")


def _name_en(el):
    for name in el.findall("c:Name", NS):
        if name.get(XML_LANG) == "en":
            return name.text
    return None


def _codelist_id(component):
    """The id of the codelist a dimension or attribute takes its values from, or None if it has no codelist."""
    enumeration = component.find("s:LocalRepresentation/s:Enumeration", NS)
    return CODELIST_URN.search(enumeration.text).group(1) if enumeration is not None else None


def _parse_dataflow(path):
    """The dataset's title, its dimensions (with labels for their codes) in series-key order, and flag meanings."""
    root = ET.parse(path).getroot()
    concept_labels = {concept.get("id"): _name_en(concept) for concept in root.iter(f"{{{NS['s']}}}Concept")}
    codelists = {}
    for codelist in root.iter(f"{{{NS['s']}}}Codelist"):
        code_labels = {}
        for code in codelist.findall("s:Code", NS):
            code_labels[code.get("id")] = _name_en(code)
        codelists[codelist.get("id")] = code_labels
    dimensions = {}
    for dimension in root.find(".//s:DimensionList", NS):
        dimensions[dimension.get("id")] = {
            "label": concept_labels.get(dimension.get("id")),
            "codes": codelists.get(_codelist_id(dimension), {}),
        }
    # Flags are an attribute of each observation (not a dimension), e.g. "p" = provisional, "b" = break in series
    flag_attribute = root.find(".//s:AttributeList/s:Attribute[@id='OBS_FLAG']", NS)
    flags = codelists.get(_codelist_id(flag_attribute), {}) if flag_attribute is not None else {}
    return _name_en(root.find(".//s:Dataflow", NS)), dimensions, flags


def _parse_constraint(path):
    """The values each dimension (including TIME_PERIOD) actually has in the dataset."""
    root = ET.parse(path).getroot()
    values = {}
    for region in root.iterfind(".//s:CubeRegion[@include='true']", NS):
        for key_value in region.findall("s:KeyValue", NS):
            values.setdefault(key_value.get("id"), []).extend(value.text for value in key_value.findall("s:Value", NS))
    return values


@lru_cache(maxsize=32)
def _parse_table(dataflow_path, constraint_path, cache_mtimes):
    """Combine the dataflow and the data constraint: for each dimension, the codes the dataset actually has,
    each mapped to its label (codes are kept because data is filtered by code; TIME_PERIOD codes have no label).
    """
    # cache_mtimes is unused inside the function but it serves to make lru_cache reparse when the files on disk change
    title, dimensions, flags = _parse_dataflow(dataflow_path)
    available = _parse_constraint(constraint_path)
    result = {}
    for name, dimension in dimensions.items():
        codes = available.get(name, [])
        if name == TIME_DIMENSION:
            codes = sorted(codes)
        result[name] = {"label": dimension["label"], "values": {code: dimension["codes"].get(code) for code in codes}}
    return {"title": title, "dimensions": result, "flags": flags}


def _get_table_structure(code):
    """A dataset's title, flag meanings, and each dimension's available values with their labels, in series-key order.

    Returns None if Eurostat publishes no dataset under code. Raises OSError if the structure can't be
    downloaded and there is no cached copy to fall back on.
    """
    base_url = f"{EUROSTAT_SDMX_API_URL}/structure"
    try:
        dataflow_path = ensure_cached(
            f"{base_url}/dataflow/ESTAT/{code}/1.0?references=descendants&detail=referencepartial",
            EUROSTAT_STRUCTURE_CACHE_DIR / f"{code}.dataflow.xml",
            EUROSTAT_STRUCTURE_CACHE_MAX_AGE_SECONDS,
        )
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    constraint_path = ensure_cached(
        f"{base_url}/dataconstraint/ESTAT/{code}/1.0",
        EUROSTAT_STRUCTURE_CACHE_DIR / f"{code}.constraint.xml",
        EUROSTAT_STRUCTURE_CACHE_MAX_AGE_SECONDS,
    )
    cache_mtimes = (dataflow_path.stat().st_mtime, constraint_path.stat().st_mtime)
    return _parse_table(dataflow_path, constraint_path, cache_mtimes)


def _matches(value, label, search):
    return search in value.lower() or (label is not None and search in label.lower())


def _describe_dimension(name, dimension, search, limit):
    values = dimension["values"]
    entry = {"name": name, "label": dimension["label"], "count": len(values)}
    if search:
        values = {value: label for value, label in values.items() if _matches(value, label, search)}
        entry["matches"] = len(values)
    if name == TIME_DIMENSION:
        if values:
            entry["first"], entry["last"] = next(iter(values)), next(reversed(values))
        if limit is None:
            return entry
        listed = list(values)[:limit]
    else:
        listed = dict(list(values.items())[:limit])
    entry["values"] = listed
    if len(values) > limit:
        entry["omitted"] = len(values) - limit
    return entry


@tool
def describe_eurostat_dimensions(code: str, dimension: str | None = None, search: str | None = None) -> dict | str:
    """Describe the dimensions of a Eurostat dataset or table, and the codes each dimension accepts, so that
    data can be requested for just the slice that is needed (e.g. geo=DE, unit=PC_GDP).

    Args:
        code: The dataset/table code, as returned in the "code" field by list_eurostat_toc_contents.
        dimension: If given, describe only this dimension (e.g. "geo") and list all of its values (up to a
            limit), instead of the first few values of each dimension. Use "TIME_PERIOD" to list every time period.
        search: If given, only list values whose code or label contains this text (case-insensitive),
            e.g. search="germany" to find the code for Germany in the geo dimension.

    Returns:
        A dictionary with keys:
            * code (the dataset's code, in lower case as Eurostat uses it)
            * title (the dataset's English title)
            * dimensions: a list, in the dataset's own order, of dictionaries with keys
                * name (the dimension's code, used to filter data)
                * label (what the dimension means)
                * count (number of values the dimension has in this dataset)
                * matches (number of values matching search, if search was given)
                * values (a mapping from each value's code to its label; for TIME_PERIOD, a list of periods,
                  only included when dimension="TIME_PERIOD")
                * first, last (for TIME_PERIOD only: the earliest and latest period)
                * omitted (number of further values not listed; narrow them down with dimension and/or search)
            * max_rows: the number of rows the whole dataset could have (product of all counts); actual data
              is usually sparser
    """
    if LOG_TOOL_CALLS:
        logger.info(f"Called describe_eurostat_dimensions with code = {code}, dimension = {dimension}, search = {search}")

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

    if dimension is not None and dimension not in dimensions:
        return f"{code!r} has no dimension {dimension!r}. Its dimensions are: {', '.join(dimensions)}."
    search = search.strip().lower() if search else None
    # How many values to list for each dimension to describe (None: list none, only summarise)
    if dimension is None:
        limit = EUROSTAT_MAX_VALUES_PER_DIMENSION if search else EUROSTAT_OVERVIEW_VALUES_PER_DIMENSION
        # The time dimension's periods are only listed when it is asked for by name, their range is usually enough
        limits = {name: None if name == TIME_DIMENSION else limit for name in dimensions}
    else:
        limits = {dimension: EUROSTAT_MAX_VALUES_PER_DIMENSION}

    result = {"code": code, "title": table_structure["title"]}
    result["dimensions"] = [_describe_dimension(name, dimensions[name], search, limit) for name, limit in limits.items()]
    result["max_rows"] = math.prod(len(dim["values"]) for dim in dimensions.values())
    return result
