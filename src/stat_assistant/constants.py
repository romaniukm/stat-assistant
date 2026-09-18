from pathlib import Path

EUROSTAT_TOC_URL = "https://ec.europa.eu/eurostat/api/dissemination/catalogue/toc/xml"
EUROSTAT_TOC_NS = {"nt": "urn:eu.europa.ec.eurostat.navtree"}
EUROSTAT_TOC_XML_PATH = Path(__file__).resolve().parents[2] / "data" / "Eurostat" / "table_of_contents.xml"
EUROSTAT_TOC_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
