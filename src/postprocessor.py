import re
from typing import List, Dict, Any


class TranscriptionPostprocessor:
    def __init__(self):
        pass

    def _fix_hyphenation(self, text: str) -> str:
        """Removes end-of-line hyphenation."""
        return re.sub(r"(?<=[a-z])-\s(?=[a-z])", "", text)
    
    def _fix_dots(self, text: str) -> str:
        """Fixes multiple dots in the text."""
        return re.sub(r"(?:\.+\s+)+", ". ", text)

    def process_transcriptions(
        self, document_items: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Post-processes a list of transcribed items for a full document.
        - Fixes hyphenation.
        - Infers missing speakers based on previous 'main_content' items.
        """
        processed_items = []
        current_page_idx = -1
        first_main_content_block = True
        for item_dict in document_items:
            if item_dict["page_number_in_pdf"] != current_page_idx:
                current_page_idx = item_dict["page_number_in_pdf"]
                first_main_content_block = True
            current_item = item_dict.copy()
            current_item["speaker"] = (
                current_item.get("speaker", "none").upper()
                if current_item.get("speaker", "none") not in ["none", "unknown"]
                else current_item.get("speaker", "none")
            )
            # Fix hyphenation
            current_item["content"] = self._fix_hyphenation(current_item["content"])
            # Fix multiple dots
            current_item["content"] = self._fix_dots(current_item["content"])
            if (
                current_item["type"] == "main_content"
                and current_item["speaker"] == "unknown"
            ):
                inferred_speaker = "unknown"
                for prev_item_idx in range(len(processed_items) - 1, -1, -1):
                    prev_item = processed_items[prev_item_idx]
                    if (
                        prev_item["type"] == "title" or prev_item["type"] == "header"
                    ) and not first_main_content_block:
                        break
                    if (
                        prev_item["type"] == "main_content"
                        and prev_item["speaker"] != "none"
                    ):
                        inferred_speaker = prev_item["speaker"]
                        break
                current_item["speaker"] = inferred_speaker
            processed_items.append(current_item)
            if (
                current_item.get("type") == "main_content"
                and current_item.get("speaker") != "none"
            ):
                first_main_content_block = False

        return processed_items
