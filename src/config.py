"""
Shared, dependency-free settings. ML/vLLM settings live in src/vlm_config.py.
"""

# File Paths
CONVOCATIONS_FILE = "./data/convocations.csv"
# Republic sitting numbers, used to name outputs s{LL}{NNNN} (src/sitting_names.py)
REPUBLIC_SITTINGS_FILE = "./data/republic_sittings.csv"
EARLY_OCR_DIR = "./output/ocr"
# CONVOCATIONS_FILE = "./data/convocations_30_regno_full.csv"
# EARLY_OCR_DIR = "./output/ocr-r30"
OUTPUT_DIR = "./output"

# PDF Processing
PDF_RENDER_SCALE = 4
PDF_DOWNLOAD_TIMEOUT = 120
PDF_DOWNLOAD_MAX_RETRIES = 5
PDF_DOWNLOAD_RETRY_WAIT_SECONDS = 10
PDF_DOWNLOAD_RETRY_BACKOFF = 2
PDF_DOWNLOAD_RETRY_MAX_WAIT_SECONDS = 300
PDF_DOWNLOAD_CHUNK_SIZE = 65536
PDF_DOWNLOAD_MIN_DELAY_SECONDS = 3

# Fail-fast supervision (see src/watchdog.py)
# A dead vLLM child process aborts the run immediately. The stall timeout is the
# backstop for hangs with no dead process: it must exceed the longest legitimate
# gap between heartbeats, which is a slow single page (heartbeats tick once per
# finished page) or a fully backed-off PDF download.
WATCHDOG_STALL_TIMEOUT_SECONDS = 2700
WATCHDOG_POLL_INTERVAL_SECONDS = 30

# Remote service access
HTTP_USER_AGENT = "SemParlIT/0.1 (research; +https://github.com/umilISLab/TRIPS)"
HTTP_ACCEPT = "*/*"
SPARQL_REQUEST_MIN_DELAY_SECONDS = 3
SPARQL_RETRY_MAX_WAIT_SECONDS = 300
SPARQL_TIMEOUT = 120

# Knowledge Base
SPARQL_ENDPOINT = "https://dati.camera.it/sparql"

# Document Sampling for main pipeline (set to None to process all)
SAMPLE_DOCS_CONFIG = {
    # "num_samples": 20,
    "filter_date_gte": 19480508,
    "filter_date_lte": 19960508,  # last sitting of legislature XII; XIII+ is handled by html_main.py
}
# SAMPLE_DOCS_CONFIG = None  # To process all documents in convocations file

# HTML pipeline for Republic legislatures XIII-XIX (html_main.py).
# XIII-XIV ("family B") are framed latin-1 HTML split into section files;
# XV onwards ("family A") is one XHTML report per sitting.
HTML_LEGISLATURES = list(range(13, 20))
HTML_LEGACY_LEGISLATURES = (13, 14)
HTML_RAW_DIR = "./data/html_raw"
HTML_MANIFEST_FILE = "./data/convocations_html.csv"
HTML_ROSTER_DIR = "./data/rosters"
HTML_REPORTS_DIR = "./output/reports"
HTML_REQUEST_MIN_DELAY_SECONDS = 1.2
HTML_REQUEST_TIMEOUT = 60
HTML_REQUEST_MAX_RETRIES = 6
HTML_RETRY_WAIT_SECONDS = 10
HTML_RETRY_MAX_WAIT_SECONDS = 300
# Consecutive missing sitting numbers (HTTP 404) past the last known sitting
# that end the probing of a legislature.
HTML_PROBE_STOP_AFTER_MISSING = 3
# Final reports younger than this are re-checked with a conditional GET, since
# the Chamber still corrects them for a while after publication.
HTML_REFETCH_RECENT_DAYS = 14
# A report flagged bozza="true" is a provisional draft only while recent: some
# old reports (e.g. s18_399, 2020) were never unflagged although complete.
HTML_DRAFT_MAX_AGE_DAYS = 60
