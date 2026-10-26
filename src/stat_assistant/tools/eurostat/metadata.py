import logging
import shutil
import time
import urllib.parse
import urllib.request
from functools import lru_cache

from bs4 import BeautifulSoup
from langchain.tools import tool
from markdownify import MarkdownConverter

from stat_assistant.constants import (
    EUROSTAT_METADATA_CACHE_DIR,
    EUROSTAT_METADATA_CACHE_MAX_AGE_SECONDS,
    LOG_TOOL_CALLS,
)
from stat_assistant.constants import (
    EUROSTAT_TOC_NS as NS,
)
from stat_assistant.tools.eurostat.table_of_contents import _toc_root

logger = logging.getLogger("eurostat_metadata.py")

# Ids of the two views Eurostat's metadata pages switch between
SHORT_VIEW_ID = "shortContentDisseminated"
FULL_VIEW_ID = "detailContentDisseminated"


@lru_cache(maxsize=1)
def _html_links(toc_root):
    """Map each TOC code to its HTML metadata page URL. Nested tables without their own link inherit their parent's."""
    leaves = list(toc_root.iter(f"{{{NS['nt']}}}leaf"))
    links = {}
    # The same code can appear under several themes; all copies carry the same link, so the first one wins
    for leaf in leaves:
        link = leaf.findtext("nt:metadata[@format='html']", None, NS)
        if link:
            links.setdefault(leaf.findtext("nt:code", None, NS), link)
    # Only then fall back to the parent's link, so it never shadows a nested table's own link
    for leaf in leaves:
        link = leaf.findtext("nt:metadata[@format='html']", None, NS)
        if link:
            for child in leaf.findall("nt:children/nt:leaf", NS):
                links.setdefault(child.findtext("nt:code", None, NS), link)
    return links


def _download(url, path):
    logger.info("Downloading Eurostat metadata from %s", url)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with urllib.request.urlopen(url, timeout=60) as response, open(tmp_path, "wb") as f:
        shutil.copyfileobj(response, f)
    tmp_path.replace(path)  # atomic swap so a failed download never corrupts the cache


def _ensure_page_cache(url):
    # e.g. "https://ec.europa.eu/eurostat/cache/metadata/en/irt_euryld_esms.htm"
    path = EUROSTAT_METADATA_CACHE_DIR / urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]
    if not path.exists():
        _download(url, path)
    elif time.time() - path.stat().st_mtime > EUROSTAT_METADATA_CACHE_MAX_AGE_SECONDS:
        try:
            _download(url, path)
        except OSError:
            logger.warning("Failed to refresh Eurostat metadata cache; using stale copy at %s", path)
    return path


class _EurostatMarkdownConverter(MarkdownConverter):
    """Resolves the page-relative image/annex paths used in Eurostat metadata to absolute URLs."""

    def __init__(self, base_url, **options):
        super().__init__(**options)
        self.base_url = base_url

    def convert_a(self, el, *args, **kwargs):
        if el.get("href"):
            el["href"] = urllib.parse.urljoin(self.base_url, el["href"])
        return super().convert_a(el, *args, **kwargs)

    def convert_img(self, el, *args, **kwargs):
        if el.get("src"):
            el["src"] = urllib.parse.urljoin(self.base_url, el["src"])
        return super().convert_img(el, *args, **kwargs)


def _to_markdown(el, base_url):
    # The pages use &nbsp; liberally; turn the resulting non-breaking spaces into ordinary ones
    return _EurostatMarkdownConverter(base_url, heading_style="ATX").convert(str(el)).replace("\xa0", " ")


def _omit_contact(full_view):
    """Replace the contents of the "1. Contact" section, keeping its heading so the section numbering stays intact."""
    anchor = full_view.find("a", class_="bookm-concept", attrs={"name": "contact"})
    if anchor is None:
        return
    panel = anchor.find_parent("button").find_next_sibling("div", class_="panel")
    panel.clear()
    panel.append(BeautifulSoup("<p>(Contact details omitted.)</p>", "html.parser"))


@tool
def fetch_eurostat_table_metadata(code: str, full_metadata: bool = False) -> str:
    """Fetch the reference metadata (methodology, definitions, quality notes) for a Eurostat dataset or table,
    to help interpret its data correctly.

    Args:
        code: The dataset/table code, as returned in the "code" field by list_eurostat_toc_contents.
        full_metadata: If False (default), return the short metadata: data description, concepts and
            definitions, statistical unit and population, reference area and period, unit of measure,
            accuracy, data compilation, source data, frequency, timeliness and comparability. If True,
            return the full metadata, which adds e.g. data revision, coherence, statistical processing,
            release policy, annexes and footnotes, but can be much longer.

    Returns:
        The metadata as Markdown text. Some metadata documents have no short version; in that case a
        message says so and gives the size of the full metadata, which can be fetched with full_metadata=True.
    """
    if LOG_TOOL_CALLS:
        logger.info(f"Called fetch_eurostat_table_metadata with code = {code}, full_metadata = {full_metadata}")

    url = _html_links(_toc_root()).get(code)
    if url is None:
        return f"No reference metadata is available for {code!r} (unknown code, or no metadata published for it)."
    try:
        path = _ensure_page_cache(url)
    except OSError as e:  # only raised when there is no cached copy to fall back on
        return f"Could not download the metadata for {code!r} from {url}: {e}. Try again later."
    with open(path, encoding="utf-8") as f:
        page = BeautifulSoup(f, "html.parser")
    for svg in page.find_all("svg"):  # accordion arrow icons, whose <title> text would leak into the Markdown
        svg.decompose()

    full_view = page.find(id=FULL_VIEW_ID)
    if full_view is None:
        raise ValueError(f"No metadata content found in {url}")
    _omit_contact(full_view)
    short_view = page.find(id=SHORT_VIEW_ID)

    if full_metadata:
        body = _to_markdown(full_view, url)
    elif short_view is not None:
        body = _to_markdown(short_view, url)
    else:
        full_size = len(_to_markdown(full_view, url))
        return (
            f"No short metadata is available for {code!r} (metadata document: {url}). The full metadata is "
            f"about {full_size:,} characters long; call again with full_metadata=True to get it."
        )

    kind = "Full" if full_metadata else "Short"
    return f"# {kind} reference metadata for {code}\nSource: {url}\n\n{body}"
