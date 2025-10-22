# TODO speaker molteplici, "Pantano, Di Sant'Onofrio, Modica, Di Lorenzo, Pipitene"
# TODO check if speaker role is in the content, e.g. "speaker": "CAVOUR", "content": "presidente del Consiglio"
# TODO check change in PRESIDENTE during the session (sr26002)

import re
from typing import List, Dict, Set, Callable, Tuple
import string
import unicodedata
import numpy as np
from thefuzz import fuzz
from weighted_levenshtein import lev
from kb_retriever import Person


def remove_accents(input_str):
    """
    Removes accents from a string by converting it to its closest ASCII representation.
    """
    # Normalize the string into 'NFD' form (Normalization Form D)
    # This separates base characters from their diacritical marks
    nfkd_form = unicodedata.normalize("NFD", input_str)

    # Encode to ASCII, ignoring non-ASCII characters (the accents)
    # and then decode back to a string
    return "".join([c for c in nfkd_form if not unicodedata.combining(c)])


def weighted_levenshtein_ratio(s1: str, s2: str) -> float:
    """
    Computes the weighted Levenshtein distance between two strings.
    Uses custom weights for insertions and deletions.
    """
    vowels = "AEIOUY"
    consonants = "BCDFGHJKLMNPQRSTVWXZ"
    substitute_costs = np.ones((128, 128), dtype=np.float64)

    for i in range(128):
        substitute_costs[i, i] = 0

    for v1 in vowels:
        for v2 in vowels:
            if v1 != v2:
                substitute_costs[ord(v1), ord(v2)] = 0.4

    for c in consonants:
        for v in vowels:
            substitute_costs[ord(c), ord(v)] = 1.5
            substitute_costs[ord(v), ord(c)] = 1.5

    dist = lev(
        remove_accents(s1), remove_accents(s2), substitute_costs=substitute_costs
    )
    max_len = max(len(s1), len(s2))
    if max_len == 0:
        return 100
    return (1 - dist / max_len) * 100


def normalize(text: str) -> str:
    return re.sub(
        r"(?<!\b[a-zA-Z])\.|[^\w\s.]", " ", (remove_accents(text) or "").strip().upper()
    )


def extract_presidente_text(document_data: List[Dict]) -> str:
    for item in document_data:
        if (
            item.get("page_number_in_pdf") == 1
            and "PRESIDENZA" in item.get("content", "").upper()
        ):
            return (
                item["content"]
                .upper()
                .split("PRESIDENZA", 1)[1]
                .strip()
                .translate(str.maketrans("", "", string.punctuation))
            )
    return ""


def fuzzy_candidates(
    key_extractor: Callable,
    target: str,
    people: List,
    threshold: int,
    scorer: Callable = fuzz.ratio,
) -> List[Tuple[str, str, int, List[str]]]:
    """
    Returns list of (uri, fullname, score, roles) for all p in people
    where scorer(key_extractor(p), target) >= threshold.
    Roles are retained for later disambiguation.
    """
    results = []
    for p in people:
        key = key_extractor(p) or ""
        score = scorer(remove_accents(key), target)
        if score >= threshold:
            results.append((p, score))
    return results


def disambiguate(
    candidates: List[Tuple[Person, int]],
    speaker_name: str,
    speaker_role: str,
    full_text: str,
    threshold: int,
) -> Set[str]:
    if not candidates:
        return set()

    # 1) highest fuzzy score
    max_score = max(c[1] for c in candidates)
    top = [c for c in candidates if c[1] == max_score]
    if len(top) == 1:
        return {top[0][0].uri}

    # 2) filter by matching speaker_role to candidate roles
    if speaker_role:
        role_matched = []
        for p, _ in top:
            for r in p.roles:
                r_score = fuzz.token_set_ratio(r, speaker_role)
                if r_score >= threshold:
                    role_matched.append((p, r_score))
                    break
        if role_matched:
            max_role_score = max(r[1] for r in role_matched) if role_matched else 0
            role_matched = [r for r in role_matched if r[1] == max_role_score]
            if len(role_matched) == 1:
                return {role_matched[0][0].uri}
            top = role_matched

    # 3) tie-break by fullname similarity
    fn_scores = [
        (p, fuzz.partial_token_sort_ratio(remove_accents(p.fullname), speaker_name))
        for p, _ in top
    ]
    best_score = max(s[1] for s in fn_scores)
    best = [s for s in fn_scores if s[1] == best_score]
    if len(best) == 1 and best[0][1] >= threshold:
        return {best[0][0].uri}
    if len(best) == 1:
        return set()

    # 4) tie-break by abbreviated name
    if "." in speaker_name:
        abbr_scores = [
            (
                p,
                fuzz.token_set_ratio(
                    remove_accents(p.surname) + " " + p.name[0] + ".", speaker_name
                ),
            )
            for p, _ in best
        ]
        best_abbr = max(s[1] for s in abbr_scores)
        best = [s for s in abbr_scores if s[1] == best_abbr]
        if len(best) == 1 and best[0][1] >= threshold:
            return {best[0][0].uri}

    # 5) mention in full text
    mentioned = [c for c in best if remove_accents(c[0].fullname) in full_text]
    if mentioned:
        return {c[0].uri for c in mentioned}

    # 6) weighted distance
    weighted_scores = [
        (c[0], weighted_levenshtein_ratio(c[0].fullname, speaker_name)) for c in best
    ]
    best_weighted = max(s[1] for s in weighted_scores)
    best = [s for s in weighted_scores if s[1] == best_weighted]
    if len(best) == 1 and best[0][1] >= threshold:
        return {best[0][0].uri}

    # fallback: all best URIs
    return {c[0].uri for c in best if c[1] >= threshold}


def match_speakers_to_uris(speakers, known_people, document_data, threshold=75):
    """
    Matches speaker names to URIs based on known people in the session.
    Returns a dictionary mapping speaker names to URIs.
    """
    full_text = "\n".join(item.get("content", "") for item in document_data).upper()
    presidente_text = extract_presidente_text(document_data)

    unresolved: Dict[str, Set[str]] = {}
    result: Dict[str, Set[str]] = {}

    # first pass: individual matching
    for raw in speakers:
        parts = [p.strip() for p in raw.split(",", 1)]
        name, role = normalize(parts[0]), normalize(parts[1]) if len(parts) > 1 else ""

        # skip generic
        if re.search(
            r"(?<![a-zA-Z])(VOCI|DEPUTATO|VOCE|DEPUTATI|MAESTÀ)(?![a-zA-Z])", name
        ):
            result[raw] = set()
            continue

        if any(r in name for r in ["PRESIDENTE", "MINISTRO"]):
            role = name
            name = ""

        # gather candidates
        candidates = []
        # Special case for "PRESIDENTE"
        if role in ["PRESIDENTE", "IL PRESIDENTE"]:
            if presidente_text:
                for p in known_people:
                    # Check if surname is in the text after "PRESIDENZA" and "PRESIDENZA" is in roles
                    if remove_accents(p.surname) in presidente_text and any(
                        "UFFICIO DI PRESIDENZA" in r for r in p.roles
                    ):
                        candidates.append((p, 0))
            if not candidates:
                for p in known_people:
                    if any("UFFICIO DI PRESIDENZA" in r for r in p.roles):
                        candidates.append((p, 0))

            if "VICE" in presidente_text:
                role = "VICEPRESIDENTE: UFFICIO DI PRESIDENZA"
            else:
                role = "PRESIDENTE: UFFICIO DI PRESIDENZA"
            name = presidente_text
        else:
            # surname/fullname pipelines
            pipelines = [
                (lambda p: p.surname, fuzz.ratio),
                (lambda p: p.surname, fuzz.token_set_ratio),
                (lambda p: p.fullname, fuzz.ratio),
                (lambda p: p.fullname, fuzz.token_set_ratio),
                (lambda p: p.surname, fuzz.partial_ratio),
                (lambda p: p.surname, fuzz.partial_token_set_ratio),
                (lambda p: p.fullname, fuzz.partial_ratio),
                (lambda p: p.fullname, fuzz.partial_token_set_ratio),
            ]
            for idx, (extractor, scorer) in enumerate(pipelines):
                candidates = fuzzy_candidates(
                    extractor, name, known_people, threshold, scorer
                )
                if candidates and idx % 2 == 1:
                    break
            # role match
            if not candidates and role:
                for p in known_people:
                    for r in p.roles:
                        score = fuzz.partial_ratio(r, role)
                        if score >= threshold:
                            candidates.append((p, score))
            if not candidates and role:
                for p in known_people:
                    for r in p.roles:
                        score = fuzz.partial_ratio(r, name)
                        if score >= threshold:
                            candidates.append((p, score))

        # disambiguate
        result[raw] = disambiguate(candidates, name, role, full_text, threshold)
        if not result[raw] or len(result[raw]) > 1:
            unresolved[raw] = set(candidates)

    # second pass: unresolved -> try matching other resolved speakers
    resolved = {s: uris for s, uris in result.items() if len(uris) == 1}
    for s, sc in unresolved.items():
        max_score = max(c[1] for c in sc) if sc else 0
        best_candidates = [c for c in sc if c[1] == max_score]

        best_match = max(
            list(resolved.keys()) + ["VOCI", "DEPUTATO", "VOCE", "DEPUTATI", "MAESTÀ"],
            key=lambda c: fuzz.ratio(s, c),
        )
        match_score = fuzz.ratio(s, best_match)
        if match_score >= threshold and match_score >= max_score:
            result[s] = resolved.get(best_match, set())
        elif max_score >= threshold:
            result[s] = {c[0].uri for c in best_candidates}
        else:
            result[s] = {c[0].uri for c in sc}

    return result
