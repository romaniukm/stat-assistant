from pathlib import Path

LOG_TOOL_CALLS = True

# Eurostat table of contents specifics
EUROSTAT_TOC_URL = "https://ec.europa.eu/eurostat/api/dissemination/catalogue/toc/xml"
EUROSTAT_TOC_NS = {"nt": "urn:eu.europa.ec.eurostat.navtree"}
EUROSTAT_TOC_XML_PATH = Path(__file__).resolve().parents[2] / "data" / "Eurostat" / "table_of_contents.xml"
EUROSTAT_TOC_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60

# Eurostat reference metadata (ESMS/SIMS reports, downloaded as HTML pages)
EUROSTAT_METADATA_CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "Eurostat" / "metadata_html"
EUROSTAT_METADATA_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60

# Default model to use
DEFAULT_MODEL = "google_genai:gemini-3.5-flash-lite"
