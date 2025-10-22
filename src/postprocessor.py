import re
from typing import List, Dict, Any


class TranscriptionPostprocessor:
    def __init__(self):
        self.SENTENCE_TERMINATORS = (".", "?", "!")
        self.ROLE_KEYWORDS = (
            "presidente",
            "ministro",
            "sottosegretario",
            "relatore",
            "commissario",
        )

    def _fix_hyphenation(self, text: str) -> str:
        """Removes end-of-line hyphenation."""
        return re.sub(r"(?<=[a-z])-\s(?=[a-z])", "", text)

    def _fix_dots(self, text: str) -> str:
        """
        Fixes multiple dots in the text, preserving ellipses (...).
        """

        def replacer(match: re.Match) -> str:
            # Count the number of dots in the matched sequence.
            dot_count = match.group(0).count(".")
            # If there are exactly three dots, it's an ellipsis.
            if dot_count == 3:
                return "... "
            # Otherwise, it's a sentence terminator that needs to be fixed.
            else:
                return ". "

        # This regex finds any sequence of 2 or more dots, with or without spaces,
        # and passes the match to our replacer function.
        return re.sub(r"(\s*\.\s*){2,}", replacer, text)

    def _extract_speaker_role(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """
        Extracts a speaker's role from the beginning of the content if it matches
        a specific pattern (e.g., starts lowercase, contains a role keyword, ends with a period).
        """
        speaker = item.get("speaker", "none")
        content = item.get("content", "").strip()

        # Condition 1: Speaker is known.
        # Condition 2: Content is not empty and starts with a lowercase letter.
        if speaker not in ["none", "unknown"] and content and content[0].islower():
            # Split content at the first period.
            parts = content.split(".", 1)
            if len(parts) > 1:
                potential_role = parts[0]
                remaining_content = parts[1].strip()

                # Condition 3: The part before the period contains a role keyword.
                if any(
                    keyword in potential_role.lower() for keyword in self.ROLE_KEYWORDS
                ):
                    # It's a match! Update the speaker and content.
                    item["speaker"] = f"{speaker}, {potential_role.upper()}"
                    item["content"] = remaining_content
        return item

    def _merge_consecutive_items(
        self, items: List[Dict[str, Any]], merge_across_pages: bool
    ) -> List[Dict[str, Any]]:
        """
        Merges consecutive items if they share the same speaker and the first item
        does not end with sentence-terminating punctuation.
        """
        if not items:
            return []

        merged_items = [items[0]]
        for current_item in items[1:]:
            prev_item = merged_items[-1]

            # Define conditions for merging
            speakers_match = prev_item.get("speaker") == current_item.get(
                "speaker"
            ) and prev_item.get("speaker") not in ["none", "unknown"]

            prev_ends_without_punctuation = (
                not prev_item["content"].strip().endswith(self.SENTENCE_TERMINATORS)
            )

            pages_allow_merge = (
                prev_item["page_number_in_pdf"] == current_item["page_number_in_pdf"]
                or merge_across_pages
            )

            if speakers_match and prev_ends_without_punctuation and pages_allow_merge:
                # Merge content from current_item into prev_item
                prev_item["content"] += " " + current_item["content"]
            else:
                # No merge, so append the current item as a new one
                merged_items.append(current_item)

        return merged_items

    def process_transcriptions(
        self, document_items: List[Dict[str, Any]], merge_across_pages: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Post-processes a list of transcribed items for a full document.

        Args:
            document_items (List[Dict[str, Any]]): The list of raw transcription items.
            merge_across_pages (bool): If True, allows merging of items across page breaks.
                                        Defaults to False.
        """

        # Pre-process items to prepare them for merging
        pre_processed_items = []
        current_page_idx = -1
        first_main_content_block = True
        for item_dict in document_items:
            if item_dict["page_number_in_pdf"] != current_page_idx:
                current_page_idx = item_dict["page_number_in_pdf"]
                first_main_content_block = True

            current_item = item_dict.copy()

            # Standardize speaker format
            current_item["speaker"] = (
                current_item.get("speaker", "none").upper()
                if current_item.get("speaker", "none") not in ["none", "unknown"]
                else current_item.get("speaker", "none")
            )

            # Extract speaker role if applicable
            current_item = self._extract_speaker_role(current_item)

            # Fix dots
            current_item["content"] = self._fix_dots(current_item["content"])

            # Infer speaker for 'unknown' main content
            if (
                current_item["type"] == "main_content"
                and current_item["speaker"] == "unknown"
            ):
                inferred_speaker = "unknown"
                for prev_item in reversed(pre_processed_items):
                    if (
                        prev_item["type"] in ["title", "header"]
                        and not first_main_content_block
                    ):
                        break
                    if (
                        prev_item["type"] == "main_content"
                        and prev_item["speaker"] != "none"
                    ):
                        inferred_speaker = prev_item["speaker"]
                        break
                current_item["speaker"] = inferred_speaker

            pre_processed_items.append(current_item)

            if (
                current_item.get("type") == "main_content"
                and current_item.get("speaker") != "none"
            ):
                first_main_content_block = False

        # Merge consecutive items based on the pre-processed data
        merged_items = self._merge_consecutive_items(
            pre_processed_items, merge_across_pages
        )

        # Apply final content fixes to the merged items
        final_processed_items = []
        for item in merged_items:
            item["content"] = self._fix_hyphenation(item["content"])
            final_processed_items.append(item)

        return final_processed_items
