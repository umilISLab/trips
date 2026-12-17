"""
Shared, dependency-free settings. ML/vLLM settings live in src/vlm_config.py.
"""

# File Paths
CONVOCATIONS_FILE = "./data/convocations.csv"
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
HTTP_USER_AGENT = "SemParlIT/0.1 (research; contact: sergio.picascia@unimi.it)"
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
    "filter_date_lte": 19960508,  # last sitting of legislature XII
}
# SAMPLE_DOCS_CONFIG = None  # To process all documents in convocations file

