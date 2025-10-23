import os
import sys
import re
import string
from collections import defaultdict
from PIL import Image
import pytesseract
import jiwer

sys.path.append("./src")

from config import (
    VLM_SAMPLING_PARAMS,
    TESSERACT_CONFIG,
)
from vlm_handler import VLMHandler
from postprocessor import TranscriptionPostprocessor
from kb_retriever import KnowledgeBaseRetriever
from utils import save_json
from speaker_matcher import match_speakers_to_uris


PREDICTIONS_PATH = "./evaluation/predictions/"
JPG_PATH = "./evaluation/gold_standard_jpg/"
TXT_PATH = "./evaluation/gold_standard/"
XML_PATH = "./evaluation/gold_standard_xml/"


def normalize_text(text):
    """Lowercase, remove punctuation, and collapse whitespace."""
    text = text.lower()
    # Remove punctuation
    text = text.translate(str.maketrans("", "", string.punctuation + "«»—"))
    # Collapse whitespace (e.g., multiple spaces, newlines) into single spaces
    text = re.sub(r"\s+", " ", text).strip()
    return text


def main():
    # Initialize components
    vlm = VLMHandler()
    postproc = TranscriptionPostprocessor()
    kb_retriever = KnowledgeBaseRetriever()

    # known_people_in_session = kb_retriever.get_people_in_session()

    os.makedirs(PREDICTIONS_PATH, exist_ok=True)
    os.makedirs(PREDICTIONS_PATH + "raw", exist_ok=True)

    # Load gold standard transcriptions
    gold_standard_transcriptions = []
    for txt_file in sorted(os.listdir(TXT_PATH)):
        if txt_file.endswith(".txt"):
            with open(TXT_PATH + txt_file, "r") as f:
                gold_standard_transcriptions.append(f.read().strip())

    # Load images
    pages_data = []
    for i, img_file in enumerate(sorted(os.listdir(JPG_PATH))):
        if img_file.endswith(".jpg"):
            image = Image.open(JPG_PATH + img_file)
            pages_data.append(
                (image, pytesseract.image_to_string(image, config=TESSERACT_CONFIG), i)
            )

    transcribed_items = vlm.transcribe_document_pages(
        pages_data, VLM_SAMPLING_PARAMS, PREDICTIONS_PATH + "raw"
    )

    documents = defaultdict(list)
    for item in transcribed_items:
        documents[item["page_number_in_pdf"]].append(item)
    documents = list(documents.values())

    postprocessed_documents = [
        postproc.process_transcriptions(doc) for doc in documents
    ]

    wer = []
    cer = []
    norm_wer = []
    norm_cer = []

    for idx, document in enumerate(postprocessed_documents):
        # speakers_to_link = set()
        # for item in document:
        #     extracted_speaker = item.get("speaker", "none")
        #     if extracted_speaker and extracted_speaker.lower() != "none":
        #         speakers_to_link.add(extracted_speaker)
        # matched_uris = match_speakers_to_uris(
        #     speakers_to_link, known_people_in_session, document
        # )
        # for item in document:
        #     item["speaker_uri"] = list(
        #         matched_uris.get(item.get("speaker", "none"), ["none"])
        #     )
        save_json(
            document, f"{PREDICTIONS_PATH}/{document[0]['page_number_in_pdf']}.json"
        )

        output_parts = []
        last_speaker = None
        for item in document:
            if item["type"] == "page-header":
                continue
            current_speaker = item["speaker"]
            content = item["content"]

            if current_speaker == last_speaker:
                if output_parts:
                    output_parts.append(" " + content)
            else:
                if output_parts:
                    output_parts.append("\n")
                if current_speaker and current_speaker not in ["none", "unknown"]: ]:
                    output_parts.append(f"{current_speaker}. {content}")
                else:
                    output_parts.append(content)
            last_speaker = current_speaker
        ocr_text = "".join(output_parts)
        with open(
            f"{PREDICTIONS_PATH}/{document[0]['page_number_in_pdf']}_ocr.txt", "w"
        ) as f:
            f.write(ocr_text)
        wer.append(jiwer.wer(gold_standard_transcriptions[idx], ocr_text))
        cer.append(jiwer.cer(gold_standard_transcriptions[idx], ocr_text))

        normalized_ground_truth = normalize_text(gold_standard_transcriptions[idx])
        normalized_extracted = normalize_text(ocr_text)
        norm_wer.append(jiwer.wer(normalized_ground_truth, normalized_extracted))
        norm_cer.append(jiwer.cer(normalized_ground_truth, normalized_extracted))

    with open(f"{PREDICTIONS_PATH}/metrics.txt", "w") as f:
        f.write("Word Error Rate (WER):\n")
        for w in wer:
            f.write(f"{w}\t")
        f.write("\n")

        f.write(f"Average: {sum(wer) / len(wer)}\n")
        f.write(f"Max: {max(wer)}\n")
        f.write(f"Min: {min(wer)}\n\n")

        f.write("Character Error Rate (CER):\n")
        for c in cer:
            f.write(f"{c}\t")
        f.write("\n")

        f.write(f"Average: {sum(cer) / len(cer)}\n")
        f.write(f"Max: {max(cer)}\n")
        f.write(f"Min: {min(cer)}\n\n")

        f.write("Normalized Word Error Rate (Norm WER):\n")
        for nw in norm_wer:
            f.write(f"{nw}\t")
        f.write("\n")

        f.write(f"Average: {sum(norm_wer) / len(norm_wer)}\n")
        f.write(f"Max: {max(norm_wer)}\n")
        f.write(f"Min: {min(norm_wer)}\n\n")

        f.write("Normalized Character Error Rate (Norm CER):\n")
        for nc in norm_cer:
            f.write(f"{nc}\t")
        f.write("\n")

        f.write(f"Average: {sum(norm_cer) / len(norm_cer)}\n")
        f.write(f"Max: {max(norm_cer)}\n")
        f.write(f"Min: {min(norm_cer)}\n")

    print("\n--- Evaluation Finished ---")


if __name__ == "__main__":
    os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"

    main()
