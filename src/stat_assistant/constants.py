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

# Eurostat SDMX 3.0 API, used for everything about a single dataset: its structure, available values and data
EUROSTAT_SDMX_API_URL = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/3.0"
EUROSTAT_SDMX_NS = {
    "s": "http://www.sdmx.org/resources/sdmxml/schemas/v3_0/structure",
    "c": "http://www.sdmx.org/resources/sdmxml/schemas/v3_0/common",
}

# Dataset structure (dimensions and labels) and data constraint (values actually present), two XML files per dataset
EUROSTAT_STRUCTURE_CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "Eurostat" / "structure"
EUROSTAT_STRUCTURE_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
# Values listed per dimension when all dimensions are described (the first ones, in Eurostat's order)
EUROSTAT_OVERVIEW_VALUES_PER_DIMENSION = 30
# Most values listed for one dimension, when it is asked for by name or searched; beyond this the agent has to search
EUROSTAT_MAX_VALUES_PER_DIMENSION = 200

# Eurostat data (SDMX-CSV 2.0 responses from the SDMX 3.0 API), one file per distinct query
EUROSTAT_DATA_CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "Eurostat" / "data_csv"
EUROSTAT_DATA_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
# Requests that could return more rows than this are refused before downloading, with advice on narrowing them
EUROSTAT_FETCH_MAX_ROWS = 100_000
# Rows of a fetched table shown to the model; the full table stays in Python
EUROSTAT_FETCH_PREVIEW_ROWS = 50
# Values listed for each flag in a fetch result (e.g. which values are provisional); beyond this only a count is given
EUROSTAT_FETCH_FLAGGED_VALUES_LISTED = 20

# Charts made by the plot tool
PLOTS_DIR = Path(__file__).resolve().parents[2] / "data" / "plots"
# Also return the chart to the model as an image, so it can check what it drew
PLOT_RETURN_IMAGE = True
# Most series on one chart: the colour palette keeps 8 distinguishable when only neighbours in the order touch,
# as in line and bar charts, but only 3 when any two can touch, as in scatter charts
PLOT_MAX_SERIES = 8
PLOT_MAX_SCATTER_SERIES = 3
# Most bars on one chart; beyond this they are too thin to read
PLOT_MAX_BARS = 60

# Default model to use
DEFAULT_MODEL = "google_genai:gemini-3.5-flash-lite"
