import io
import os
import time
from email.utils import parsedate_to_datetime
from typing import Iterator, Tuple, Any, Dict

import requests
import pandas as pd
import pypdfium2 as pdfium

from .config import (
    HTTP_ACCEPT,
    HTTP_USER_AGENT,
    PDF_DOWNLOAD_CHUNK_SIZE,
    PDF_DOWNLOAD_MIN_DELAY_SECONDS,
    PDF_DOWNLOAD_TIMEOUT,
    PDF_DOWNLOAD_MAX_RETRIES,
    PDF_DOWNLOAD_RETRY_WAIT_SECONDS,
    PDF_DOWNLOAD_RETRY_BACKOFF,
    PDF_DOWNLOAD_RETRY_MAX_WAIT_SECONDS,
    PDF_RENDER_SCALE,
    OUTPUT_DIR,
)
from .sitting_names import SittingNamer
from .watchdog import heartbeat

RETRYABLE_DOWNLOAD_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class DocumentProcessor:
    def __init__(self, convocations_file: str, sep: str = ";"):
        self.convocations_df = pd.read_csv(convocations_file, sep=sep)
        self.http = requests.Session()
        self.http.headers.update(
            {
                "User-Agent": HTTP_USER_AGENT,
                "Accept": f"application/pdf,{HTTP_ACCEPT};q=0.8",
                "Connection": "close",
            }
        )
        self._last_pdf_request_time = 0.0
        self.namer = SittingNamer()
        os.makedirs(OUTPUT_DIR, exist_ok=True)

    def file_id(self, seduta_id: str) -> str:
        """Output name stem for a seduta id (see src/sitting_names.py)."""
        return self.namer.file_id(seduta_id)

    def load_convocations(self, sample_config: Dict = None) -> pd.DataFrame:
        """
        Loads convocations, optionally sampling them.
        sample_config = {"num_samples": int, "filter_date_lte": int, "filter_date_gte": int}
        """
        df = self.convocations_df[self.convocations_df["is_assemblea"] == 1].copy()
        df = df[df["seduta_url"].notnull()]
        if sample_config:
            if (
                "filter_date_lte" in sample_config
                and sample_config["filter_date_lte"] is not None
            ):
                df = df[df["seduta_date"] <= sample_config["filter_date_lte"]]
            if (
                "filter_date_gte" in sample_config
                and sample_config["filter_date_gte"] is not None
            ):
                df = df[df["seduta_date"] >= sample_config["filter_date_gte"]]
            if (
                "num_samples" in sample_config
                and sample_config["num_samples"] is not None
            ):
                if len(df) < sample_config["num_samples"]:
                    print(
                        f"Warning: Requested {sample_config['num_samples']} samples, but only {len(df)} available after filtering. Returning all {len(df)}."
                    )
                    df = df.sample(
                        len(df)
                    )  # sample all available if less than requested
                else:
                    df = df.sample(sample_config["num_samples"])
        return df

    @staticmethod
    def build_pdf_output_name(doc_id: str, pdf_index: int, doc_date: int) -> str:
        """Name of the per-PDF working directories (page outputs, OCR input), which
        keep the index of the PDF within the sitting."""
        return f"{doc_id}_{pdf_index:02d}-{str(doc_date)}"

    @staticmethod
    def build_output_name(doc_id: str, pdf_index: int, doc_date: int) -> str:
        """Name of a sitting's processed JSON: `{doc_id}-{YYYYMMDD}`.

        Every sitting of the PDF pipeline has a single source document. Should a
        sitting ever list more than one, the later ones keep their index
        (`{doc_id}_{NN}-{YYYYMMDD}`) rather than overwrite the first.
        """
        if pdf_index == 0:
            return f"{doc_id}-{str(doc_date)}"
        return f"{doc_id}_{pdf_index:02d}-{str(doc_date)}"

    def get_processed_output_path(
        self, doc_id: str, pdf_index: int, doc_date: int
    ) -> str:
        output_name = self.build_output_name(doc_id, pdf_index, doc_date)
        return os.path.join(OUTPUT_DIR, "processed", f"{output_name}.json")

    def processed_output_exists(
        self, doc_id: str, pdf_index: int, doc_date: int
    ) -> bool:
        output_path = self.get_processed_output_path(doc_id, pdf_index, doc_date)
        return os.path.isfile(output_path) and os.path.getsize(output_path) > 0

    def _respect_pdf_delay(self) -> None:
        elapsed = time.monotonic() - self._last_pdf_request_time
        wait_seconds = PDF_DOWNLOAD_MIN_DELAY_SECONDS - elapsed
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        self._last_pdf_request_time = time.monotonic()

    @staticmethod
    def _retry_after_seconds(response, fallback_seconds: int) -> int:
        if response is None:
            return fallback_seconds

        retry_after = response.headers.get("Retry-After")
        if not retry_after:
            return fallback_seconds

        try:
            return max(int(retry_after), fallback_seconds)
        except ValueError:
            try:
                retry_time = parsedate_to_datetime(retry_after)
                delta = retry_time.timestamp() - time.time()
                return max(int(delta), fallback_seconds)
            except (TypeError, ValueError, OverflowError):
                return fallback_seconds

    @staticmethod
    def _expected_pdf_length(response, downloaded_before: int) -> int | None:
        content_range = response.headers.get("Content-Range")
        if content_range and "/" in content_range:
            total = content_range.rsplit("/", 1)[-1]
            if total != "*":
                try:
                    return int(total)
                except ValueError:
                    return None

        content_length = response.headers.get("Content-Length")
        try:
            content_length_int = int(content_length) if content_length else None
        except ValueError:
            return None

        if content_length_int is None:
            return None
        if response.status_code == 206:
            return downloaded_before + content_length_int
        return content_length_int

    @staticmethod
    def _append_pdf_response(response, content: bytearray) -> None:
        for chunk in response.iter_content(chunk_size=PDF_DOWNLOAD_CHUNK_SIZE):
            if chunk:
                content.extend(chunk)

    @staticmethod
    def _validate_pdf_content(content: bytearray, expected_length: int | None) -> None:
        if expected_length is not None and len(content) < expected_length:
            raise requests.exceptions.ChunkedEncodingError(
                f"incomplete PDF response: got {len(content)} bytes, "
                f"expected {expected_length}"
            )
        if not content:
            raise requests.exceptions.RequestException("empty PDF response")
        if not bytes(content).lstrip().startswith(b"%PDF-"):
            raise requests.exceptions.RequestException(
                "response does not look like a PDF"
            )

    def download_pdf(self, url: str) -> io.BytesIO:
        """Downloads a PDF from a URL, retrying transient failures."""
        wait_seconds = PDF_DOWNLOAD_RETRY_WAIT_SECONDS
        attempts = PDF_DOWNLOAD_MAX_RETRIES + 1
        content = bytearray()
        expected_length = None

        for attempt in range(attempts):
            try:
                headers = {}
                downloaded_before = len(content)
                if downloaded_before:
                    headers["Range"] = f"bytes={downloaded_before}-"

                self._respect_pdf_delay()
                response = self.http.get(
                    url=url,
                    timeout=PDF_DOWNLOAD_TIMEOUT,
                    stream=True,
                    headers=headers,
                )
                response.raise_for_status()

                if downloaded_before and response.status_code != 206:
                    content.clear()
                    downloaded_before = 0

                expected_length = self._expected_pdf_length(response, downloaded_before)
                self._append_pdf_response(response, content)
                self._validate_pdf_content(content, expected_length)
                return io.BytesIO(bytes(content))
            except requests.exceptions.RequestException as e:
                status_code = getattr(getattr(e, "response", None), "status_code", None)
                is_retryable = (
                    status_code is None
                    or status_code in RETRYABLE_DOWNLOAD_STATUS_CODES
                )
                is_last_attempt = attempt == attempts - 1

                if is_last_attempt or not is_retryable:
                    print(f"Error downloading {url}: {e}")
                    return io.BytesIO()

                print(
                    f"Error downloading {url}: {e}. "
                    f"Retrying in {wait_seconds} seconds "
                    f"(attempt {attempt + 2}/{attempts})."
                )
                heartbeat()  # a fully backed-off retry chain is slow, not stalled
                time.sleep(
                    self._retry_after_seconds(
                        getattr(e, "response", None), wait_seconds
                    )
                )
                wait_seconds = min(
                    wait_seconds * PDF_DOWNLOAD_RETRY_BACKOFF,
                    PDF_DOWNLOAD_RETRY_MAX_WAIT_SECONDS,
                )

    def extract_pages_from_pdf(
        self,
        pdf_content: io.BytesIO,
        ocr_files_dir: str,
        scale: int = PDF_RENDER_SCALE,
    ) -> Iterator[Tuple[Any, str, int]]:
        """
        Converts PDF pages to images and loads pre-computed OCR text from files..
        Yields (PIL_Image, ocr_text_all, page_index).
        """
        pdf = pdfium.PdfDocument(pdf_content)

        try:
            for i, page in enumerate(pdf):
                image = page.render(scale=scale).to_pil()
                # The bitmap is independent of the page, so release the page's
                # native buffers now instead of waiting for garbage collection.
                page.close()
                page_index = i
                ocr_file_path = os.path.join(ocr_files_dir, f"{page_index+1:04d}.txt")

                with open(ocr_file_path, "r", encoding="utf-8") as f:
                    ocr_text = f.read()

                yield image, ocr_text, page_index
                del image
        finally:
            pdf.close()

    def setup_pdf_output_directory(
        self, doc_id: str, pdf_index: int, doc_date: int
    ) -> str:
        """Creates and returns the output directory for a specific PDF."""
        pdf_dir_name = self.build_pdf_output_name(doc_id, pdf_index, doc_date)
        full_pdf_dir = os.path.join(OUTPUT_DIR, pdf_dir_name)
        os.makedirs(full_pdf_dir, exist_ok=True)
        return full_pdf_dir
