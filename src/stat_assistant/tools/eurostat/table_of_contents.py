import logging
import shutil
import time
import urllib.request
import xml.etree.ElementTree as ET
from functools import lru_cache

from langchain.tools import tool

from stat_assistant.constants import (
    EUROSTAT_TOC_CACHE_MAX_AGE_SECONDS,
    EUROSTAT_TOC_URL,
    LOG_TOOL_CALLS,
)
from stat_assistant.constants import (
    EUROSTAT_TOC_NS as NS,
)
from stat_assistant.constants import (
    EUROSTAT_TOC_XML_PATH as TOC_XML_PATH,
)

logger = logging.getLogger("eurostat_navigator.py")


def _download_toc():
    logger.info("Downloading Eurostat table of contents from %s", EUROSTAT_TOC_URL)
    TOC_XML_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = TOC_XML_PATH.with_suffix(".xml.tmp")
    with urllib.request.urlopen(EUROSTAT_TOC_URL, timeout=60) as response, open(tmp_path, "wb") as f:
        shutil.copyfileobj(response, f)
    tmp_path.replace(TOC_XML_PATH)  # atomic swap so a failed download never corrupts the cache


def _ensure_toc_cache():
    if not TOC_XML_PATH.exists():
        _download_toc()
        return
    if time.time() - TOC_XML_PATH.stat().st_mtime <= EUROSTAT_TOC_CACHE_MAX_AGE_SECONDS:
        return
    try:
        _download_toc()
    except OSError:
        logger.warning("Failed to refresh Eurostat TOC cache; using stale copy at %s", TOC_XML_PATH)


@lru_cache(maxsize=1)
def _parse_toc(cache_mtime):
    # cache_mtime is unused here, it only makes lru_cache reparse when the file on disk changes
    return ET.parse(TOC_XML_PATH).getroot()


def _toc_root():
    _ensure_toc_cache()
    return _parse_toc(TOC_XML_PATH.stat().st_mtime)


def _text(node, tag):
    el = node.find(f"nt:{tag}", NS)
    return el.text if el is not None else None


def _text_en(node, tag):
    el = node.find(f"nt:{tag}[@language='en']", NS)
    return el.text if el is not None else None


def _metadata_link(node):
    el = node.find("nt:metadata[@format='html']", NS)
    return el.text if el is not None else None


def _child_path(xpath, tag, code):
    segment = f"nt:{tag}[nt:code='{code}']"
    return f"{xpath}/nt:children/{segment}" if xpath else segment


def _resolve_node(root, xpath):
    """Resolve xpath to its node, plus the English titles of each ancestor along the way."""
    if not xpath:
        return root, []
    node = root
    ancestor_titles = []
    for i, segment in enumerate(xpath.split("/nt:children/")):
        query = segment if i == 0 else f"nt:children/{segment}"
        node = node.find(query, NS)
        if node is None:
            raise ValueError(f"No node found at xpath: {xpath!r}")
        ancestor_titles.append(_text_en(node, "title"))
    return node, ancestor_titles


def _theme_path_str(ancestor_titles, title):
    return " > ".join([*ancestor_titles, title])


def _subtheme_row(branch, xpath, ancestor_titles):
    title = _text_en(branch, "title")
    return {
        "title": title,
        "code": _text(branch, "code"),
        "xpath": xpath,
        "theme_path": _theme_path_str(ancestor_titles, title),
    }


def _table_row(leaf, xpath, ancestor_titles):
    title = _text_en(leaf, "title")
    return {
        "title": title,
        "code": _text(leaf, "code"),
        "type": leaf.attrib.get("type"),
        "xpath": xpath,
        "theme_path": _theme_path_str(ancestor_titles, title),
        "lastUpdate": _text(leaf, "lastUpdate"),
        "lastModified": _text(leaf, "lastModified"),
        "dataStart": _text(leaf, "dataStart"),
        "dataEnd": _text(leaf, "dataEnd"),
        "values": _text(leaf, "values"),
        "source": _text_en(leaf, "source"),
        "unit": _text_en(leaf, "unit"),
        "shortDescription": _text_en(leaf, "shortDescription"),
        "metadata": _metadata_link(leaf),
    }


@tool
def list_eurostat_toc_contents(xpath: str) -> dict:
    """List contents of a theme path (which may include sub-themes and/or individual tables)
    Args:
        xpath: XPath specifying a node in the Eurostat XML tree. Pass an
            empty string to list the top-level themes at the document root.

    Returns:
        Dictionary with keys "subthemes" and/or "tables" (a table node may have children with more specific data).

        subthemes is a list of dictionaries, with keys:
            * title (a descriptive title)
            * code (a short identifier)
            * xpath (pass this back in as xpath to list this subtheme's own contents)
            * theme_path (human-readable breadcrumb including this subtheme itself, e.g. "Database by themes > Economy and finance")

        tables is a list of dictionaries, with keys including:
            * title (a descriptive title)
            * code (a short identifier)
            * xpath (pass this back in as xpath to list a table's own nested tables, if any)
            * theme_path (human-readable breadcrumb including this table itself, e.g. "Database by themes > Economy and finance > Some table title")
            * lastUpdate
            * lastModified
            * dataStart
            * dataEnd
            * values (number of values in the table)
            * source
            * unit
            * shortDescription
            * metadata (a link to an html document explaining more about the data in the table)
    """
    if LOG_TOOL_CALLS:
        logger.info(f"Called list_eurostat_toc_contents with xpath = {xpath}")

    root = _toc_root()
    node, ancestor_titles = _resolve_node(root, xpath)

    is_root = node is root
    branches = root.findall("nt:branch", NS) if is_root else node.findall("nt:children/nt:branch", NS)
    leaves = [] if is_root else node.findall("nt:children/nt:leaf", NS)

    result = {}
    if branches:
        result["subthemes"] = [
            _subtheme_row(branch, _child_path(xpath, "branch", _text(branch, "code")), ancestor_titles)
            for branch in branches
        ]
    if leaves:
        result["tables"] = [
            _table_row(leaf, _child_path(xpath, "leaf", _text(leaf, "code")), ancestor_titles)
            for leaf in leaves
        ]
    return result
