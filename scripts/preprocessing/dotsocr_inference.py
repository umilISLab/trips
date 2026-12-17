import json
import os
import sys
import tempfile
import ast
import shutil
import time
import re
import requests
import pandas as pd

from dots_ocr.parser import DotsOCRParser
from dots_ocr.utils.consts import MIN_PIXELS, MAX_PIXELS

HOST = "127.0.0.1"
PORT = 8000
OUTPUT_DIR = "../../output/ocr/"
PROMPT_MODE = "prompt_layout_all_en"
CONVOCATIONS_FILE = "../../data/convocations.csv"
# Republic sittings are named s{LL}{NNNN} (see src/sitting_names.py)
REPUBLIC_SITTINGS_FILE = "../../data/republic_sittings.csv"

MAX_RETRIES = 3
INITIAL_RETRY_DELAY = 2  # seconds
MAX_RETRY_DELAY = 30  # seconds
PDF_DOWNLOAD_CHUNK_SIZE = 65536
PDF_DOWNLOAD_MIN_DELAY_SECONDS = 3
HTTP_USER_AGENT = "SemParlIT/0.1 (research; +https://github.com/umilISLab/TRIPS)"

last_pdf_request_time = 0.0


def respect_pdf_delay():
    global last_pdf_request_time

    elapsed = time.monotonic() - last_pdf_request_time
    wait_seconds = PDF_DOWNLOAD_MIN_DELAY_SECONDS - elapsed
    if wait_seconds > 0:
        time.sleep(wait_seconds)
    last_pdf_request_time = time.monotonic()


def download_pdf_with_retry(pdf_url, output_path, max_retries=MAX_RETRIES):
    """
    Downloads a PDF with retry logic and exponential backoff.

    Args:
        pdf_url (str): URL of the PDF to download.
        output_path (str): Path where the PDF should be saved.
        max_retries (int): Maximum number of retry attempts.

    Returns:
        bool: True if download succeeded, False otherwise.

    Raises:
        Exception: Re-raises the last exception if all retries fail.
    """
    retry_delay = INITIAL_RETRY_DELAY
    last_exception = None

    for attempt in range(max_retries + 1):
        try:
            if attempt > 0:
                print(
                    f"[Client] Retry attempt {attempt}/{max_retries} after {retry_delay}s delay..."
                )
                time.sleep(retry_delay)

            print(f"[Client] Downloading from {pdf_url}...")
            respect_pdf_delay()
            response = requests.get(
                pdf_url,
                timeout=120,
                stream=True,
                headers={
                    "User-Agent": HTTP_USER_AGENT,
                    "Accept": "application/pdf,*/*;q=0.8",
                    "Connection": "close",
                },
            )
            response.raise_for_status()

            content = bytearray()
            for chunk in response.iter_content(chunk_size=PDF_DOWNLOAD_CHUNK_SIZE):
                if chunk:
                    content.extend(chunk)

            expected_length = response.headers.get("Content-Length")
            try:
                expected_length_int = int(expected_length) if expected_length else None
            except ValueError:
                expected_length_int = None

            if expected_length_int is not None and len(content) < expected_length_int:
                raise requests.exceptions.ChunkedEncodingError(
                    f"incomplete PDF response: got {len(content)} bytes, "
                    f"expected {expected_length_int}"
                )
            if not content:
                raise requests.exceptions.RequestException(
                    "empty PDF response", response=response
                )
            if not bytes(content).lstrip().startswith(b"%PDF-"):
                raise requests.exceptions.RequestException(
                    "response does not look like a PDF", response=response
                )

            with open(output_path, "wb") as f:
                f.write(content)

            print(f"[Client] Download successful!")
            return True

        except requests.exceptions.Timeout as e:
            last_exception = e
            print(
                f"[Client] Download timeout (attempt {attempt + 1}/{max_retries + 1}): {e}",
                file=sys.stderr,
            )

        except requests.exceptions.ConnectionError as e:
            last_exception = e
            print(
                f"[Client] Connection error (attempt {attempt + 1}/{max_retries + 1}): {e}",
                file=sys.stderr,
            )

        except requests.exceptions.RequestException as e:
            last_exception = e
            print(
                f"[Client] Request error (attempt {attempt + 1}/{max_retries + 1}): {e}",
                file=sys.stderr,
            )

        # Calculate next retry delay with exponential backoff
        retry_delay = min(retry_delay * 2, MAX_RETRY_DELAY)

    # All retries exhausted
    print(
        f"[Client] FAILED to download {pdf_url} after {max_retries + 1} attempts",
        file=sys.stderr,
    )
    raise last_exception


def post_process_and_clean(final_dir, temp_output_dir, temp_filename_base):
    """
    Processes the raw parser output to create clean .txt files and then cleans up.

    Args:
        final_dir (str): The clean output directory.
        temp_output_dir (str): The messy parser output dir.
        temp_filename_base (str): The base name of the temp files.
    """
    print(f"[Post-Process] Starting post-processing for: {temp_output_dir}")

    if not os.path.isdir(temp_output_dir):
        print(
            f"[Post-Process] WARNING: Temporary output directory not found. Skipping.",
            file=sys.stderr,
        )
        return

    # 1. Find the number of pages by looking at the output files
    page_files = [f for f in os.listdir(temp_output_dir) if f.endswith(".json")]
    if not page_files:
        print(
            "[Post-Process] WARNING: No JSON output files found. Nothing to process.",
            file=sys.stderr,
        )
        shutil.rmtree(temp_output_dir)  # Clean up the empty dir
        print(f"[Post-Process] Cleaned up empty temporary directory: {temp_output_dir}")
        return

    # Extract page numbers to find the max page index
    page_indices = []
    for f in page_files:
        match = re.search(r"_page_(\d+)\.json$", f)
        if match:
            page_indices.append(int(match.group(1)))

    num_pages = max(page_indices) + 1 if page_indices else 0

    # 2. Process each page in order
    for page_index in range(num_pages):
        page_num_str = f"{page_index + 1:04d}"
        extracted_text = ""

        json_filename = f"{temp_filename_base}_page_{page_index}.json"
        md_filename = f"{temp_filename_base}_page_{page_index}.md"
        json_filepath = os.path.join(temp_output_dir, json_filename)
        md_filepath = os.path.join(temp_output_dir, md_filename)

        # --- Primary Method: Extract from JSON ---
        try:
            if not os.path.exists(json_filepath):
                raise FileNotFoundError("JSON file does not exist.")

            with open(json_filepath, "r", encoding="utf-8") as f:
                data = json.load(f)

            # Ensure data is a list of objects as expected
            if not isinstance(data, list):
                data = ast.literal_eval(data)

            texts = [item["text"] for item in data if "text" in item and item["text"]]
            extracted_text = "\n\n".join(texts)
            print(
                f"[Post-Process] Successfully extracted text from JSON for page {page_index + 1}."
            )

        # --- Fallback Method: Use Markdown file ---
        except (json.JSONDecodeError, FileNotFoundError, TypeError, SyntaxError) as e:
            print(
                f"[Post-Process] Could not process JSON for page {page_index + 1} ({e}). Falling back to .md file.",
                file=sys.stderr,
            )
            if os.path.exists(md_filepath):
                with open(md_filepath, "r", encoding="utf-8") as f:
                    extracted_text = f.read()
                print(
                    f"[Post-Process] Successfully extracted text from Markdown for page {page_index + 1}."
                )
            else:
                print(
                    f"[Post-Process] ERROR: Fallback .md file not found for page {page_index + 1}. Page will be empty.",
                    file=sys.stderr,
                )
                extracted_text = ""  # Ensure it's an empty string if both fail

        # 3. Save the final .txt file to the clean directory
        output_txt_filename = f"{page_num_str}.txt"
        output_txt_filepath = os.path.join(final_dir, output_txt_filename)
        with open(output_txt_filepath, "w", encoding="utf-8") as f:
            f.write(extracted_text)

    print(f"[Post-Process] All pages processed. Final text files saved in: {final_dir}")

    # 4. Clean up the temporary directory
    try:
        shutil.rmtree(temp_output_dir)
        print(
            f"[Post-Process] Successfully cleaned up temporary directory: {temp_output_dir}"
        )
    except OSError as e:
        print(
            f"[Post-Process] ERROR: Failed to clean up temporary directory {temp_output_dir}: {e}",
            file=sys.stderr,
        )


def process_single_pdf(parser: DotsOCRParser, pdf_url: str, output_folder_name: str):
    """
    Downloads, processes, and saves the results for a single PDF URL.
    """
    print(f"\n----- Processing PDF: {pdf_url} -----")

    final_output_dir = os.path.join(OUTPUT_DIR, output_folder_name)
    os.makedirs(final_output_dir, exist_ok=True)

    # 1. Download the PDF to a temporary file
    temp_pdf_file = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False, dir=final_output_dir
        ) as f:
            temp_pdf_file = f.name

        # Download with retry logic
        download_pdf_with_retry(pdf_url, temp_pdf_file)

        temp_filename_base = os.path.splitext(os.path.basename(temp_pdf_file))[0]

        # 2. Call the parser to process the local temporary file
        print(f"[Client] Submitting to parser.")
        parser.parse_file(
            input_path=temp_pdf_file,
            output_dir=final_output_dir,
            prompt_mode=PROMPT_MODE,
        )
        print(
            f"[Client] Successfully processed and saved results for {output_folder_name}."
        )

        messy_output_dir = os.path.join(final_output_dir, temp_filename_base)
        post_process_and_clean(final_output_dir, messy_output_dir, temp_filename_base)

    except requests.exceptions.RequestException as e:
        print(f"[Client] FAILED to download {pdf_url}: {e}", file=sys.stderr)
    except Exception as e:
        print(f"[Client] FAILED to process {pdf_url}: {e}", file=sys.stderr)
    finally:
        # 3. Clean up the temporary file
        if temp_pdf_file and os.path.exists(temp_pdf_file):
            os.remove(temp_pdf_file)


def main():
    """
    Main client logic that reads PDF URLs and processes them sequentially.
    """
    # 1. Read PDF URLs
    docs_to_process = pd.read_csv(CONVOCATIONS_FILE, sep=";")

    docs_to_process = docs_to_process[~docs_to_process["seduta_url"].isna()]
    docs_to_process = docs_to_process.sort_values(
        by=["seduta_date", "seduta_uri"], ascending=True
    )

    print("--- [Client] Starting Batch OCR Job ---")
    print(f"Found {len(docs_to_process)} PDF(s) to process.")
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # 2. Instantiate the parser
    parser = DotsOCRParser(
        ip=HOST,
        port=PORT,
        dpi=200,
        num_thread=64,
        min_pixels=MIN_PIXELS,
        max_pixels=MAX_PIXELS,
        max_completion_tokens=16384,
    )

    file_ids = {}
    if os.path.isfile(REPUBLIC_SITTINGS_FILE):
        republic = pd.read_csv(REPUBLIC_SITTINGS_FILE, sep=";", dtype=str)
        republic = republic.dropna(subset=["file_id"])
        file_ids = dict(zip(republic["seduta_id"], republic["file_id"]))

    # 3. Loop through each URL and process it
    for _, row in docs_to_process.iterrows():
        seduta_uri = row["seduta_uri"]
        seduta_id = seduta_uri.split("/")[-1]
        file_id = file_ids.get(seduta_id, seduta_id)
        date = row["seduta_date"]

        pdf_urls = row["seduta_url"].split("|")
        for pdf_idx, pdf_url in enumerate(pdf_urls):
            output_folder_name = f"{file_id}_{pdf_idx:02d}-{str(date)}"
            process_single_pdf(parser, pdf_url, output_folder_name)

    print("\n--- [Client] Batch OCR Job Finished ---")


if __name__ == "__main__":
    main()
