from typing import Any, Dict, Iterator, List, Tuple
from transformers import AutoProcessor
from vllm import LLM, SamplingParams
from qwen_vl_utils import process_vision_info

from config import DEVICE, TENSOR_PARALLEL_SIZE, MODEL_PATH, PROCESSOR_PATH, VLLM_PARAMS
from utils import parse_vlm_json_output, robust_json_load, save_json


class VLMHandler:
    VLM_TRANSCRIPTION_SYSTEM_PROMPT = (
        "You are an expert AI specializing in transcribing historical parliamentary records. "
        "Your task is to accurately extract structured information from document pages, "
        "including text, speaker, and content type, adhering strictly to the provided JSON schema. "
        "Pay close attention to layout cues and OCR text for reading order and content segmentation. "
    )

    VLM_TRANSCRIPTION_USER_PROMPT_TEMPLATE = """Transcribe accurately the following page taken from a historical Italian Parliamentary document. Use the OCR transcript as guidance for reading order, but mainly rely on the image for the content to transcribe.
    
    Split the sentences and extract:
        - speaker_name: the name of the speaker (e.g., "PRESIDENTE", "DEPRETIS", "FACTA, MINISTRO DELL'INTERNO", ...). If not present, infer it from previous sentences on the same page. The speaker remains consistent until a new speaker is explicitly mentioned in uppercase or a new section clearly begins. If not applicable (e.g. for headers, titles or notes), use "none"; if it cannot be inferred (e.g. when at the beginning of the page the text continues from the previous page) use "unknown".
        - sentence_type: the type of the sentence ("header", "title", "main_content", "note", "footnote")
        - sentence_content: the complete transcription of the sentence

    Return the result in JSON using the following schema:
    [
        {{
            "speaker": "<speaker_name>",
            "type": "<sentence_type>",
            "content": "<sentence_content>"
        }}
    ]

    For example:

    input:
    della guerra per l'esercizio finanziario 1900-1901. 
    Atti Parlamentari — 3945 - Camera dei Deputati
    LEGISLATURA XX — 1ª SESSIONE — DISCUSSIONI — TORNATA DEL 28 GENNAIO 1898
    CX.
    TORNATA DI VENERDÌ 28 GENNAIO 1898
    SANTINI . . . . . . . . . . . . . . . . . . . . 3954
    IL PRESIDENTE mette ai voti tale proposizione.
    (La Camera l'adotta all'unanimità).
    Significa poi che domani si farebbe risultare delle acclamazioni nel processo verbale.
    BROFFERIO, ministro dell'agricoltura. Si pre se nt aro no al la Ca me ra tre pe ti zio ni co i nu me ri 78 12, 78 13 e 78 16 .
    Voci. Segua! Continui!
    (!) Il verbale tace di questa elezione. - Ci consta però dagli archivi della
    Camera eh' essa fu effettivamente approvata in seduta.
    
    output:
    ```json
    [
        {{
            "speaker": "unknown",
            "type": "main_content",
            "content": "della guerra per l'esercizio finanziario 1900-1901."
        }},
        {{
            "speaker": "none",
            "type": "header",
            "content": "Atti Parlamentari — 3945 - Camera dei Deputati"
        }},
        {{
            "speaker": "none",
            "type": "header",
            "content": "LEGISLATURA XX — 1ª SESSIONE — DISCUSSIONI — TORNATA DEL 28 GENNAIO 1898"
        }},
        {{
            "speaker": "none",
            "type": "title",
            "content": "CX. TORNATA DI VENERDÌ 28 GENNAIO 1898"
        }},
        {{
            "speaker": "none",
            "type": "main_content",
            "content": "SANTINI 3954"
        }},
        {{
            "speaker": "PRESIDENTE",
            "type": "main_content",
            "content": "mette ai voti tale proposizione."
        }},
        {{
            "speaker": "none",
            "type": "note",
            "content": "(La Camera l'adotta all'unanimità)."
        }},
        {{
            "speaker": "PRESIDENTE",
            "type": "main_content",
            "content": "Significa poi che domani si farebbe risultare delle acclamazioni nel processo verbale."
        }},
        {{
            "speaker": "BROFFERIO, MINISTRO DELL'AGRICOLTURA",
            "type": "main_content",
            "content": "Si presentarono alla Camera tre petizioni coi numeri 7812, 7813 e 7816."
        }},
        {{
            "speaker": "VOCI",
            "type": "main_content",
            "content": "Segua! Continui!"
        }},
        {{
            "speaker": "none",
            "type": "footnote",
            "content": "(1) Il verbale tace di questa elezione. - Ci consta però dagli archivi della Camera ch'essa fu effettivamente approvata in seduta."
        }}
    ]
    
    OCR transcript:
    {ocr_text}
    """

    def __init__(self):
        if TENSOR_PARALLEL_SIZE > 1:
            self.model = LLM(
                model=MODEL_PATH,
                tensor_parallel_size=TENSOR_PARALLEL_SIZE,
                **VLLM_PARAMS,
            )
        else:
            self.model = LLM(
                model=MODEL_PATH,
                device=DEVICE,
                **VLLM_PARAMS,
            )
        self.processor = AutoProcessor.from_pretrained(
            PROCESSOR_PATH, trust_remote_code=True, use_fast=False
        )
        self.tokenizer = self.processor.tokenizer

    def _prepare_page_input(self, image: Any, ocr_text: str):
        messages = [
            {"role": "system", "content": self.VLM_TRANSCRIPTION_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "image": image,
                        "min_pixels": 256 * 28 * 28,
                        "max_pixels": 1280 * 28 * 28,
                    },
                    {
                        "type": "text",
                        "text": self.VLM_TRANSCRIPTION_USER_PROMPT_TEMPLATE.format(
                            ocr_text=ocr_text
                        ),
                    },
                ],
            },
        ]
        prompt = self.processor.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        image_inputs, _ = process_vision_info(messages)
        return {"prompt": prompt, "multi_modal_data": {"image": image_inputs}}

    def transcribe_document_pages(
        self,
        pages_data: Iterator[Tuple[Any, str, int]],
        sampling_params,
        output_dir: str,
    ) -> List[Dict]:
        """
        Transcribes pages from a single PDF, saves individual page results, and returns aggregated results.
        pages_data yields (image, ocr_text, page_index).
        Returns a list of all successfully parsed JSON objects from all pages.
        """
        llm_page_inputs = []
        page_indices = []

        debug_ocr_texts = []

        for image, ocr_text, page_idx in pages_data:
            llm_page_inputs.append(self._prepare_page_input(image, ocr_text))
            page_indices.append(page_idx)
            debug_ocr_texts.append(ocr_text)

        raw_outputs = self.model.generate(
            llm_page_inputs, sampling_params=SamplingParams(**sampling_params)
        )

        all_page_items = []
        for i, output in enumerate(raw_outputs):
            page_idx = page_indices[i]
            output_text = output.outputs[0].text
            parsed_json_str = parse_vlm_json_output(output_text)
            output_data = robust_json_load(parsed_json_str)

            if output_data is not None and isinstance(output_data, list):
                save_json(output_data, f"{output_dir}/{page_idx + 1:03d}.json")
                for item in output_data:  # Add page context to each item
                    if isinstance(item, dict):
                        item["page_number_in_pdf"] = page_idx + 1
                all_page_items.extend(output_data)
            else:
                print(
                    f"Error decoding JSON or unexpected format for page {page_idx + 1}. Saving raw output."
                )
                with open(
                    f"{output_dir}/{page_idx + 1:03d}_error.txt", "w", encoding="utf-8"
                ) as f:
                    f.write(output_text)

        return all_page_items
