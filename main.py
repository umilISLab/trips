import argparse
import faulthandler
import os
import signal
import sys
import traceback

import pandas as pd

from src.config import (
    CONVOCATIONS_FILE,
    OUTPUT_DIR,
    SAMPLE_DOCS_CONFIG,
    EARLY_OCR_DIR,
    WATCHDOG_POLL_INTERVAL_SECONDS,
    WATCHDOG_STALL_TIMEOUT_SECONDS,
)
from src.document_processor import DocumentProcessor
from src.postprocessor import TranscriptionPostprocessor
from src.kb_retriever import KnowledgeBaseRetriever
from src.utils import save_json
from src.speaker_matcher import match_speakers_to_uris
from src.watchdog import PipelineWatchdog, heartbeat

os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(os.path.join(OUTPUT_DIR, "processed"), exist_ok=True)


def get_seduta_id(doc_metadata: pd.Series) -> str:
    return doc_metadata["seduta_uri"].split("/")[-1]


def get_file_id(doc_metadata: pd.Series, doc_processor: DocumentProcessor) -> str:
    """Output name stem: `s{LL}{NNNN}` for Republic sittings, the seduta id otherwise."""
    return doc_processor.file_id(get_seduta_id(doc_metadata))


def build_pdf_tasks(
    doc_metadata: pd.Series,
    doc_processor: DocumentProcessor,
    overwrite: bool = False,
) -> list[dict]:
    file_id = get_file_id(doc_metadata, doc_processor)
    date = doc_metadata["seduta_date"]
    pdf_links = doc_metadata["seduta_url"].split("|")
    tasks = []

    for pdf_idx, pdf_url in enumerate(pdf_links):
        processed_output_path = doc_processor.get_processed_output_path(
            file_id, pdf_idx, date
        )
        already_processed = doc_processor.processed_output_exists(
            file_id, pdf_idx, date
        )

        tasks.append(
            {
                "pdf_idx": pdf_idx,
                "pdf_count": len(pdf_links),
                "pdf_url": pdf_url,
                "processed_output_path": processed_output_path,
                "already_processed": already_processed,
                "should_process": overwrite or not already_processed,
            }
        )

    return tasks


def collect_document_work(
    convocations_to_process: pd.DataFrame,
    doc_processor: DocumentProcessor,
    overwrite: bool = False,
) -> tuple[list[tuple[pd.Series, list[dict]]], dict]:
    document_work = []
    stats = {"total_pdfs": 0, "already_processed": 0, "pending": 0}

    for _, doc_row in convocations_to_process.iterrows():
        tasks = build_pdf_tasks(doc_row, doc_processor, overwrite=overwrite)
        selected_tasks = [task for task in tasks if task["should_process"]]

        stats["total_pdfs"] += len(tasks)
        stats["already_processed"] += sum(
            1 for task in tasks if task["already_processed"]
        )
        stats["pending"] += len(selected_tasks)

        if selected_tasks:
            document_work.append((doc_row, selected_tasks))

    return document_work, stats


def print_missing_outputs(
    convocations_to_process: pd.DataFrame,
    doc_processor: DocumentProcessor,
) -> None:
    missing_count = 0
    for _, doc_row in convocations_to_process.iterrows():
        seduta_uri = doc_row["seduta_uri"]
        file_id = get_file_id(doc_row, doc_processor)
        date = doc_row["seduta_date"]
        tasks = build_pdf_tasks(doc_row, doc_processor, overwrite=False)
        for task in tasks:
            if task["already_processed"]:
                continue
            missing_count += 1
            print(
                f"{doc_processor.build_output_name(file_id, task['pdf_idx'], date)}\t"
                f"{seduta_uri}\t"
                f"{task['pdf_url']}\t"
                f"{task['processed_output_path']}"
            )

    print(f"\nMissing processed outputs: {missing_count}")


def process_single_document(
    doc_metadata: pd.Series,
    pdf_tasks: list[dict],
    doc_processor: DocumentProcessor,
    vlm,
    postproc: TranscriptionPostprocessor,
    kb_retriever: KnowledgeBaseRetriever,
):
    """Processes a single document end-to-end."""
    # Imported here, not at module level: src.vlm_config loads torch and vLLM,
    # which `--check-missing` does not need.
    from src.vlm_config import VLM_SAMPLING_PARAMS

    seduta_uri = doc_metadata["seduta_uri"]
    seduta_id = get_seduta_id(doc_metadata)
    file_id = get_file_id(doc_metadata, doc_processor)
    # seduta_id = doc_metadata["seduta_url"].split("/")[-1].split(".pdf")[0]
    date = doc_metadata["seduta_date"]
    print(f"\n--- Processing Seduta: {seduta_uri} - Date: {date} ---")
    # print(f"\n--- Processing Seduta: {seduta_id} - Date: {date} ---")

    # 1. Retrieve people from Knowledge Base for this session
    known_people_in_session = kb_retriever.get_people_in_session(seduta_uri, date)

    # 2. Process each PDF associated with the document
    for task in pdf_tasks:
        pdf_idx = task["pdf_idx"]
        pdf_url = task["pdf_url"]
        print(f"Processing PDF {pdf_idx + 1}/{task['pdf_count']}: {pdf_url}")

        pdf_content = doc_processor.download_pdf(pdf_url)
        if len(pdf_content.getbuffer()) == 0:
            print(f"  Skipping PDF {pdf_url} due to download error.")
            continue

        pdf_output_dir = doc_processor.setup_pdf_output_directory(
            file_id, pdf_idx, date
        )

        pdf_dir_name = doc_processor.build_pdf_output_name(file_id, pdf_idx, date)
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
        final_doc_output_path = task["processed_output_path"]
        save_json(postprocessed_data, final_doc_output_path)

        print(
            f"Final processed output for document {seduta_id}_{pdf_idx} saved to: {final_doc_output_path}"
        )


def parse_args():
    parser = argparse.ArgumentParser(description="Run the SemParlIT OCR pipeline.")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Reprocess every detected PDF, even when output/processed already has a JSON file.",
    )
    parser.add_argument(
        "--check-missing",
        action="store_true",
        help="List PDFs without a processed JSON output and exit before loading the VLM.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    # Load convocations to process
    doc_processor = DocumentProcessor(CONVOCATIONS_FILE)
    convocations_to_process = doc_processor.load_convocations(
        sample_config=SAMPLE_DOCS_CONFIG
    )

    print(f"\nLoaded {len(convocations_to_process)} documents to process.")

    if args.check_missing:
        print_missing_outputs(convocations_to_process, doc_processor)
        return

    document_work, stats = collect_document_work(
        convocations_to_process, doc_processor, overwrite=args.overwrite
    )
    if args.overwrite:
        print(
            f"Overwrite enabled: processing all {stats['pending']} PDFs "
            f"from {len(document_work)} documents."
        )
    else:
        print(
            f"Detected {stats['already_processed']}/{stats['total_pdfs']} PDFs "
            f"already present in ./output/processed. "
            f"Processing {stats['pending']} missing PDFs."
        )

    if not document_work:
        print("\nNo PDFs need processing. Use --overwrite to reprocess everything.")
        return

    # Initialize components
    from src.vlm_handler import VLMHandler

    vlm = VLMHandler()
    postproc = TranscriptionPostprocessor()
    kb_retriever = KnowledgeBaseRetriever()

    # Supervise only once the engine is up, so the process snapshot covers the
    # vLLM engine core and its workers and nothing transient from model load.
    watchdog = PipelineWatchdog(
        stall_timeout_s=WATCHDOG_STALL_TIMEOUT_SECONDS,
        poll_interval_s=WATCHDOG_POLL_INTERVAL_SECONDS,
    )
    with watchdog:
        watched_pids = watchdog.watch_current_children()
        print(f"[watchdog] monitoring vLLM process(es): {watched_pids}")

        for doc_row, pdf_tasks in document_work:
            heartbeat(f"starting {get_seduta_id(doc_row)}")
            process_single_document(
                doc_row, pdf_tasks, doc_processor, vlm, postproc, kb_retriever
            )

    print("\n--- OCR Pipeline Finished ---")


if __name__ == "__main__":
    os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"

    # Lets an external `kill -ABRT <pid>` reveal where a wedged run is stuck.
    faulthandler.enable()
    faulthandler.register(signal.SIGUSR1, all_threads=True)

    exit_code = 0
    try:
        main()
    except BaseException:
        traceback.print_exc()
        exit_code = 1

    sys.stdout.flush()
    sys.stderr.flush()
    # Hard exit, on success as well as failure: vLLM's atexit teardown joins
    # engine processes that may themselves be wedged, which would leave the job
    # idle until SLURM's walltime expires instead of ending now. Every output
    # file is written and closed before this point.
    os._exit(exit_code)
