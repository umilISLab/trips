from typing import Any, Dict, Iterator, List, Tuple
from transformers import AutoProcessor
from vllm import LLM, SamplingParams
from qwen_vl_utils import process_vision_info

from config import (
    DEVICE,
    TENSOR_PARALLEL_SIZE,
    MODEL_PATH,
    PROCESSOR_PATH,
    VLLM_PARAMS,
    VLM_TRANSCRIPTION_USER_PROMPT_TEMPLATE,
    VLM_TRANSCRIPTION_SYSTEM_PROMPT,
)
from utils import parse_vlm_json_output, robust_json_load, save_json


class VLMHandler:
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
            {"role": "system", "content": VLM_TRANSCRIPTION_SYSTEM_PROMPT},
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
                        "text": VLM_TRANSCRIPTION_USER_PROMPT_TEMPLATE.format(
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
                save_json(output_data, f"{output_dir}/{page_idx + 1:04d}.json")
                for item in output_data:  # Add page context to each item
                    if isinstance(item, dict):
                        item["page_number_in_pdf"] = page_idx + 1
                all_page_items.extend(output_data)
            else:
                print(
                    f"Error decoding JSON or unexpected format for page {page_idx + 1}. Saving raw output."
                )
                with open(
                    f"{output_dir}/{page_idx + 1:04d}_error.txt", "w", encoding="utf-8"
                ) as f:
                    f.write(output_text)

        return all_page_items
