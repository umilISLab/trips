import gc
from typing import Any, Dict, Iterator, List, Tuple
from tqdm import tqdm
from transformers import AutoProcessor
from vllm import LLM, SamplingParams
from qwen_vl_utils import process_vision_info

from .vlm_config import (
    DEVICE,
    TENSOR_PARALLEL_SIZE,
    MODEL_PATH,
    PROCESSOR_PATH,
    VLLM_PARAMS,
    VLM_PAGE_BATCH_SIZE,
    VLM_TRANSCRIPTION_USER_PROMPT_TEMPLATE,
    VLM_TRANSCRIPTION_SYSTEM_PROMPT,
)
from .utils import parse_vlm_json_output, robust_json_load, save_json
from .watchdog import heartbeat


class _HeartbeatTqdm(tqdm):
    """
    vLLM's progress bar, extended to feed the watchdog.

    LLM._run_engine calls update() once per finished request, so this turns the
    generation loop into a per-page liveness signal. Without it the watchdog
    could only see the gap between whole generate() calls.
    """

    def update(self, n=1):
        heartbeat()
        return super().update(n)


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

    def _collect_page_batch(
        self,
        pages_iter: Iterator[Tuple[Any, str, int]],
        batch_size: int,
    ) -> Tuple[List[Dict], List[int]]:
        """
        Pulls up to `batch_size` pages off the iterator and preprocesses them.
        Each full-scale render is released as soon as its model input is built,
        so only the (downscaled) model inputs stay resident.
        """
        llm_page_inputs = []
        page_indices = []

        for image, ocr_text, page_idx in pages_iter:
            llm_page_inputs.append(self._prepare_page_input(image, ocr_text))
            page_indices.append(page_idx)
            del image
            heartbeat()
            if len(page_indices) >= batch_size:
                break

        return llm_page_inputs, page_indices

    def _transcribe_page_batch(
        self,
        llm_page_inputs: List[Dict],
        page_indices: List[int],
        sampling_params,
        output_dir: str,
    ) -> List[Dict]:
        """Runs one generate() call over a batch of pages and collects the results."""
        raw_outputs = self.model.generate(
            llm_page_inputs,
            sampling_params=SamplingParams(**sampling_params),
            use_tqdm=_HeartbeatTqdm,
        )
        llm_page_inputs.clear()

        batch_items = []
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
                batch_items.extend(output_data)
            else:
                print(
                    f"Error decoding JSON or unexpected format for page {page_idx + 1}. Saving raw output."
                )
                with open(
                    f"{output_dir}/{page_idx + 1:04d}_error.txt", "w", encoding="utf-8"
                ) as f:
                    f.write(output_text)

        return batch_items

    def transcribe_document_pages(
        self,
        pages_data: Iterator[Tuple[Any, str, int]],
        sampling_params,
        output_dir: str,
        batch_size: int = VLM_PAGE_BATCH_SIZE,
    ) -> List[Dict]:
        """
        Transcribes pages from a single PDF, saves individual page results, and returns aggregated results.
        pages_data yields (image, ocr_text, page_index).
        Pages are consumed and submitted in batches of `batch_size` so that host
        memory stays bounded regardless of how many pages the PDF has.
        Returns a list of all successfully parsed JSON objects from all pages.
        """
        pages_iter = iter(pages_data)
        all_page_items = []
        pages_done = 0

        while True:
            llm_page_inputs, page_indices = self._collect_page_batch(
                pages_iter, batch_size
            )
            if not page_indices:
                break

            print(
                f"  Transcribing pages {page_indices[0] + 1}-{page_indices[-1] + 1} "
                f"({len(page_indices)} pages)..."
            )
            all_page_items.extend(
                self._transcribe_page_batch(
                    llm_page_inputs, page_indices, sampling_params, output_dir
                )
            )

            pages_done += len(page_indices)
            del llm_page_inputs, page_indices
            gc.collect()

        print(f"  Transcribed {pages_done} pages.")
        return all_page_items
