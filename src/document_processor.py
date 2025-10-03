import io
import os
import concurrent.futures
from typing import Iterator, Tuple, Any, Dict

import requests
import pandas as pd
import pypdfium2 as pdfium
import tesserocr
from tqdm.auto import tqdm

from config import (
    PDF_DOWNLOAD_TIMEOUT,
    PDF_RENDER_SCALE,
    OUTPUT_DIR,
    TESSERACT_LANG,
    TESSERACT_PSM,
    TESSERACT_PATH,
)


class DocumentProcessor:
    def __init__(self, convocations_file: str):
        self.convocations_df = pd.read_csv(convocations_file, sep=";")
        # self.ocr_engine = tesserocr.PyTessBaseAPI(
        #     path=TESSERACT_PATH, lang=TESSERACT_LANG, psm=TESSERACT_PSM
        # )
        os.makedirs(OUTPUT_DIR, exist_ok=True)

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

    def download_pdf(self, url: str) -> io.BytesIO:
        """Downloads a PDF from a URL."""
        try:
            response = requests.get(url=url, timeout=PDF_DOWNLOAD_TIMEOUT)
            response.raise_for_status()  # Raises an HTTPError for bad responses (4XX or 5XX)
            return io.BytesIO(response.content)
        except requests.exceptions.RequestException as e:
            print(f"Error downloading {url}: {e}")
            return io.BytesIO()

    def _process_page(self, page_data: Tuple[int, Any]) -> Tuple[Any, str, int]:
        page_index, page = page_data
        extracted_text = tesserocr.image_to_text(
            page, lang=TESSERACT_LANG, psm=TESSERACT_PSM, path=TESSERACT_PATH
        )
        return page, extracted_text, page_index

    def extract_pages_from_pdf(
        self,
        pdf_content: io.BytesIO,
        scale: int = PDF_RENDER_SCALE,
        max_workers: int = None,
    ) -> Iterator[Tuple[Any, str, int]]:
        """
        Converts PDF pages to images and extracts bounded text.
        Yields (PIL_Image, ocr_text_all, page_index).
        """
        if max_workers is None:
            max_workers = os.cpu_count() or 1

        pdf = pdfium.PdfDocument(pdf_content)
        page_images = []
        for i, page in enumerate(pdf):
            image = page.render(scale=scale).to_pil()
            page_images.append((i, image))

        results = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_page = {
                executor.submit(self._process_page, page_data): page_data[0]
                for page_data in page_images
            }
            with tqdm(
                total=len(page_images), desc="Extracting text from PDF pages"
            ) as pbar:
                for future in concurrent.futures.as_completed(future_to_page):
                    page_index = future_to_page[future]
                    result = future.result()
                    results[page_index] = result
                    pbar.update(1)

        for i in range(len(page_images)):
            yield results[i]

    def setup_pdf_output_directory(
        self, doc_id: str, pdf_index: int, doc_date: int
    ) -> str:
        """Creates and returns the output directory for a specific PDF."""
        pdf_dir_name = f"{doc_id}-{pdf_index:02d}-{str(doc_date)}"
        full_pdf_dir = os.path.join(OUTPUT_DIR, pdf_dir_name)
        os.makedirs(full_pdf_dir, exist_ok=True)
        return full_pdf_dir
