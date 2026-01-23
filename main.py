import os
import pandas as pd

from chamberact.config import (
    CONVOCATIONS_FILE,
    OUTPUT_DIR,
    SAMPLE_DOCS_CONFIG,
    VLM_SAMPLING_PARAMS,
    EARLY_OCR_DIR,
)
from chamberact.document_processor import DocumentProcessor
from chamberact.vlm_handler import VLMHandler
from chamberact.postprocessor import TranscriptionPostprocessor
from chamberact.kb_retriever import KnowledgeBaseRetriever
from chamberact.utils import save_json
from chamberact.speaker_matcher import match_speakers_to_uris

os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(os.path.join(OUTPUT_DIR, "processed"), exist_ok=True)


def process_single_document(
    doc_metadata: pd.Series,
    doc_processor: DocumentProcessor,
    vlm: VLMHandler,
    postproc: TranscriptionPostprocessor,
    kb_retriever: KnowledgeBaseRetriever,
):
    """Processes a single document end-to-end."""
    seduta_uri = doc_metadata["seduta_uri"]
    seduta_id = seduta_uri.split("/")[-1]
    date = doc_metadata["seduta_date"]
    print(f"\n--- Processing Seduta: {seduta_uri} - Date: {date} ---")

    # 1. Retrieve people from Knowledge Base for this session
    known_people_in_session = kb_retriever.get_people_in_session(seduta_uri, date)

    # 2. Process each PDF associated with the document
    pdf_links = doc_metadata["seduta_url"].split("|")
    for pdf_idx, pdf_url in enumerate(pdf_links):
        print(f"Processing PDF {pdf_idx + 1}/{len(pdf_links)}: {pdf_url}")

        pdf_content = doc_processor.download_pdf(pdf_url)
        if len(pdf_content.getbuffer()) == 0:
            print(f"  Skipping PDF {pdf_url} due to download error.")
            continue

        pdf_output_dir = doc_processor.setup_pdf_output_directory(
            seduta_id, pdf_idx, date
        )

        pdf_dir_name = f"{seduta_id}_{pdf_idx:02d}-{str(date)}"
        ocr_input_dir = os.path.join(EARLY_OCR_DIR, pdf_dir_name)
        pages_data_iterator = doc_processor.extract_pages_from_pdf(
            pdf_content, ocr_input_dir
        )

        # Transcribe pages for this PDF
        pdf_transcribed_items = vlm.transcribe_document_pages(
            pages_data_iterator, VLM_SAMPLING_PARAMS, pdf_output_dir
        )

        # 3. Post-process transcription for the document
        print(
            f"  Post-processing {len(pdf_transcribed_items)} transcribed items for document {seduta_id}..."
        )
        postprocessed_data = postproc.process_transcriptions(
            pdf_transcribed_items, merge_across_pages=False
        )

        # 4. Link speakers to Knowledge Base entities
        speakers_to_link = set()
        for item in postprocessed_data:
            extracted_speaker = item.get("speaker", "none")
            if extracted_speaker and extracted_speaker.lower() not in [
                "none",
                "unknown",
            ]:
                speakers_to_link.add(extracted_speaker)

        matched_uris = match_speakers_to_uris(
            speakers_to_link, known_people_in_session, postprocessed_data
        )

        for item in postprocessed_data:
            item["speaker_uri"] = list(
                matched_uris.get(item.get("speaker", "none"), ["none"])
            )
            if not item["speaker_uri"]:
                item["speaker_uri"] = ["none"]

        # 5. Save final output for the document
        final_doc_output_path = os.path.join(
            OUTPUT_DIR, "processed", f"{pdf_output_dir.split('/')[-1]}.json"
        )
        save_json(postprocessed_data, final_doc_output_path)

        print(
            f"Final processed output for document {seduta_id}_{pdf_idx} saved to: {final_doc_output_path}"
        )


def main():
    # Load convocations to process
    doc_processor = DocumentProcessor(CONVOCATIONS_FILE)
    convocations_to_process = doc_processor.load_convocations(
        sample_config=SAMPLE_DOCS_CONFIG
    )

    print(f"\nLoaded {len(convocations_to_process)} documents to process.")

    # Initialize components
    vlm = VLMHandler()
    postproc = TranscriptionPostprocessor()
    kb_retriever = KnowledgeBaseRetriever()

    for _, doc_row in convocations_to_process.iterrows():
        process_single_document(doc_row, doc_processor, vlm, postproc, kb_retriever)

    print("\n--- OCR Pipeline Finished ---")


if __name__ == "__main__":
    os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"

    main()
