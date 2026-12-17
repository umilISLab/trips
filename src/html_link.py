"""
Speaker linking for the HTML pipeline.

Family A (XV-XIX): every speech carries the Chamber's idPersona, which maps
exactly to http://dati.camera.it/ocd/persona.rdf/p{idPersona}; PRESIDENTE is
linked to whoever is chairing.

Family B (XIII-XIV): reports carry names only. Names are matched against a
per-legislature roster built once from dati.camera.it (3 SPARQL queries:
deputies with mandate dates and the usage name printed in the reports,
government members of the legislature and the previous one, and the Ufficio
di Presidenza) and cached under HTML_ROSTER_DIR, so parsing runs offline.
Matching order, among people active on the sitting date: exact name, anchor
name, surname + first name, role, then the fuzzy matcher of the PDF pipeline.
"""

import datetime as dt
import json
import os
import re
import unicodedata
from collections import defaultdict

from .config import HTML_ROSTER_DIR
from .html_parse import PERSON_URI_PREFIX, SpeakerInfo

GOVERNMENT_ROLE = re.compile(r"MINISTR|SOTTOSEGRETARI|VICE\s*MINISTR|PRESIDENTE DEL CONSIGLIO", re.I)
GENERIC_SPEAKER = re.compile(r"^(VOCI|VOCE|UNA VOCE)\b")
OPEN_END = 99991231


def legislature_uri(leg: int) -> str:
    return f"http://dati.camera.it/ocd/legislatura.rdf/repubblica_{leg:02d}"


def normalize_name(text: str) -> str:
    text = unicodedata.normalize("NFD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).upper()
    return " ".join(re.sub(r"[^A-Z]+", " ", text).split())


def name_key(text: str) -> tuple:
    return tuple(sorted(normalize_name(text).split()))


def squash(text: str) -> str:
    """'LUISA DE BIASIO CALIMANI' and 'LUISA DEBIASIO CALIMANI' -> 'LUISADEBIASIOCALIMANI'."""
    return normalize_name(text).replace(" ", "")


def _range(value: str) -> tuple[int, int]:
    start, _, end = (value or "").partition("-")
    try:
        start_i = int(start)
    except ValueError:
        start_i = 0
    try:
        end_i = int(end)
    except ValueError:
        end_i = OPEN_END
    return start_i, end_i


# --------------------------------------------------------------------------- #
# Roster construction (network)
# --------------------------------------------------------------------------- #


def _q_deputies(leg: int) -> str:
    return f"""
        SELECT DISTINCT ?persona ?label ?dfn ?dsn ?pfn ?psn ?ptitle ?range WHERE {{
            ?d a ocd:deputato ; ocd:rif_leg <{legislature_uri(leg)}> ; ocd:rif_mandatoCamera ?m .
            ?m dc:date ?range .
            ?persona ocd:rif_mandatoCamera ?m ; a foaf:Person .
            OPTIONAL {{ ?d rdfs:label ?label }}
            OPTIONAL {{ ?d foaf:firstName ?dfn }}
            OPTIONAL {{ ?d foaf:surname ?dsn }}
            OPTIONAL {{ ?persona foaf:firstName ?pfn }}
            OPTIONAL {{ ?persona foaf:surname ?psn }}
            OPTIONAL {{ ?persona dc:title ?ptitle }}
        }}"""


def _q_government(leg: int) -> str:
    legs = " ".join(f"<{legislature_uri(l)}>" for l in (leg - 1, leg) if l >= 1)
    return f"""
        SELECT DISTINCT ?persona ?fn ?sn ?ptitle ?title ?range WHERE {{
            VALUES ?leg {{ {legs} }}
            ?mg a ocd:membroGoverno ; ocd:rif_leg ?leg ; ocd:rif_persona ?persona ;
                dc:date ?range ; dc:title ?title .
            OPTIONAL {{ ?mg foaf:firstName ?fn }}
            OPTIONAL {{ ?mg foaf:surname ?sn }}
            OPTIONAL {{ ?persona dc:title ?ptitle }}
        }}"""


def _q_presidency(leg: int) -> str:
    return f"""
        SELECT DISTINCT ?persona ?title ?range WHERE {{
            ?d a ocd:deputato ; ocd:rif_leg <{legislature_uri(leg)}> ;
               ocd:rif_ufficioParlamentare ?u ; ocd:rif_mandatoCamera ?m .
            ?u dc:title ?title ; dc:date ?range .
            ?persona ocd:rif_mandatoCamera ?m ; a foaf:Person .
            FILTER(CONTAINS(?title, "UFFICIO DI PRESIDENZA"))
        }}"""


def build_roster(leg: int, kb=None) -> dict:
    """Queries dati.camera.it for the people who can speak in legislature `leg`."""
    if kb is None:
        from .kb_retriever import KnowledgeBaseRetriever

        kb = KnowledgeBaseRetriever()

    persons: dict[str, dict] = {}

    def person(uri: str) -> dict:
        return persons.setdefault(
            uri, {"uri": uri, "names": set(), "first_names": set(), "surnames": set(), "periods": set()}
        )

    def add_name(p: dict, first: str | None, last: str | None, full: str | None = None):
        if first and last:
            p["names"].add(f"{first} {last}".upper())
            p["first_names"].add(first.upper())
            p["surnames"].add(last.upper())
        if full:
            p["names"].add(full.upper())

    for row in kb.query(_q_deputies(leg)):
        p = person(row["persona"])
        usage = (row.get("label") or "").split(",")[0].strip()
        add_name(p, row.get("dfn"), row.get("dsn"), usage or None)
        add_name(p, row.get("pfn"), row.get("psn"), row.get("ptitle"))
        start, end = _range(row.get("range"))
        p["periods"].add(("deputy", start, end, ""))

    for row in kb.query(_q_government(leg)):
        p = person(row["persona"])
        add_name(p, row.get("fn"), row.get("sn"), row.get("ptitle"))
        start, end = _range(row.get("range"))
        title = re.sub(r"\s*\([^)]*\)\s*$", "", row.get("title") or "").strip()
        p["periods"].add(("government", start, end, title.upper()))

    for row in kb.query(_q_presidency(leg)):
        p = person(row["persona"])
        start, end = _range(row.get("range"))
        title = (row.get("title") or "").split(",")[0].strip().upper()
        p["periods"].add(("office", start, end, title))

    return {
        "legislature": leg,
        "built_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "https://dati.camera.it/sparql",
        "persons": [
            {
                "uri": p["uri"],
                "names": sorted(p["names"]),
                "first_names": sorted(p["first_names"]),
                "surnames": sorted(p["surnames"]),
                "periods": [
                    {"kind": k, "start": s, "end": e, "title": t} for k, s, e, t in sorted(p["periods"])
                ],
            }
            for p in sorted(persons.values(), key=lambda p: p["uri"])
        ],
    }


def roster_path(leg: int) -> str:
    return os.path.join(HTML_ROSTER_DIR, f"leg{leg}.json")


def load_or_build_roster(leg: int, refresh: bool = False, kb=None) -> "Roster":
    path = roster_path(leg)
    if refresh or not os.path.isfile(path):
        data = build_roster(leg, kb)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(path + ".part", path)
        print(f"Roster for legislature {leg}: {len(data['persons'])} people -> {path}")
    with open(path, "r", encoding="utf-8") as f:
        return Roster(json.load(f))


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #


class Roster:
    def __init__(self, data: dict):
        self.leg = data["legislature"]
        self.persons = {p["uri"]: p for p in data["persons"]}
        self.by_key: dict[tuple, set[str]] = defaultdict(set)
        self.by_squash: dict[str, set[str]] = defaultdict(set)
        for p in data["persons"]:
            for name in p["names"]:
                self.by_key[name_key(name)].add(p["uri"])
                self.by_squash[squash(name)].add(p["uri"])
            for first in p["first_names"]:
                for last in p["surnames"]:
                    self.by_squash[squash(f"{first} {last}")].add(p["uri"])
                    self.by_squash[squash(f"{last} {first}")].add(p["uri"])  # anchors are surname-first
            p["_surname_keys"] = [tuple(normalize_name(s).split()) for s in p["surnames"] if normalize_name(s)]
            p["_first_tokens"] = {t for f in p["first_names"] for t in normalize_name(f).split()}
        self._cache: dict = {}

    # -- periods -----------------------------------------------------------------
    def active(self, uri: str, date: int | None, kinds=("deputy", "government", "office")) -> bool:
        if date is None:
            return True
        return any(
            per["kind"] in kinds and per["start"] <= date <= per["end"] for per in self.persons[uri]["periods"]
        )

    def _prefer(self, uris: set[str], date: int | None, role: str | None, chair: bool) -> set[str]:
        """Narrows an ambiguous candidate set by activity on the date and by role."""
        if len(uris) <= 1:
            return uris
        active = {u for u in uris if self.active(u, date)} or uris
        if len(active) <= 1:
            return active
        if chair:
            office = {u for u in active if self.active(u, date, ("office",))}
            if office:
                return office
        if role and GOVERNMENT_ROLE.search(role):
            gov = {u for u in active if self.active(u, date, ("government",))}
            if gov:
                return gov
        deputies = {u for u in active if self.active(u, date, ("deputy",))}
        return deputies or active

    # -- resolution -----------------------------------------------------------------
    def resolve(
        self,
        name: str,
        anchor: str | None = None,
        role: str | None = None,
        date: int | None = None,
        chair: bool = False,
        strict: bool = False,
    ) -> tuple[list[str], str]:
        """
        Returns (uris, method). `strict` stops after the exact and partial steps
        (used to confirm unanchored speakers, where a false positive would split
        a speech).
        """
        key = (normalize_name(name), normalize_name(anchor or ""), bool(role and GOVERNMENT_ROLE.search(role)), date, chair, strict)
        if key not in self._cache:
            self._cache[key] = self._resolve(name, anchor, role, date, chair, strict)
        return self._cache[key]

    def _resolve(self, name, anchor, role, date, chair, strict):
        for label, text, index, keyf in (
            ("exact", name, self.by_key, name_key),
            ("anchor", anchor, self.by_key, name_key),
            ("spacing", name, self.by_squash, squash),
            ("spacing", anchor, self.by_squash, squash),
        ):
            if not text:
                continue
            uris = set(index.get(keyf(text), ()))
            if uris:
                active = {u for u in uris if self.active(u, date)}
                chosen = self._prefer(active or uris, date, role, chair)
                if len(chosen) == 1:
                    return sorted(chosen), label if active else f"{label}-inactive"
                if active:
                    return sorted(chosen), f"{label}-ambiguous"

        tokens = set(normalize_name(name).split()) | set(normalize_name(anchor or "").split())
        if not tokens:
            return [], "none"

        # surname (whole, or its first word, e.g. ROGNA for ROGNA MANASSERO) + a first name
        partial = set()
        for uri, p in self.persons.items():
            if not self.active(uri, date) or not p["_first_tokens"] & tokens:
                continue
            if any(set(sk) <= tokens or (len(sk[0]) >= 3 and sk[0] in tokens) for sk in p["_surname_keys"]):
                partial.add(uri)
        chosen = self._prefer(partial, date, role, chair)
        if len(chosen) == 1:
            return sorted(chosen), "partial"
        if strict:
            return [], "none"

        # surname only, or a government role naming the surname
        surname_hits = {
            uri
            for uri, p in self.persons.items()
            if self.active(uri, date) and any(set(sk) <= tokens for sk in p["_surname_keys"])
        }
        chosen = self._prefer(surname_hits, date, role, chair)
        if len(chosen) == 1:
            return sorted(chosen), "surname"

        return self._fuzzy(name, role, date)

    def _fuzzy(self, name: str, role: str | None, date: int | None) -> tuple[list[str], str]:
        from .kb_retriever import Person
        from .speaker_matcher import match_speakers_to_uris

        people = []
        for uri, p in self.persons.items():
            if not self.active(uri, date):
                continue
            full = p["names"][0] if p["names"] else ""
            first = p["first_names"][0] if p["first_names"] else ""
            last = p["surnames"][0] if p["surnames"] else full
            gov = [per["title"] for per in p["periods"] if per["kind"] == "government" and per["start"] <= (date or 0) <= per["end"]]
            office = [per["title"] for per in p["periods"] if per["kind"] == "office" and per["start"] <= (date or 0) <= per["end"]]
            people.append(Person(uri, full, first, last, True, office, [], gov))
        raw = f"{name}, {role}" if role else name
        result = match_speakers_to_uris({raw}, people, [], threshold=85).get(raw) or set()
        uris = sorted(result)
        # HTML names are spelled correctly, so a fuzzy hit whose surname does not
        # appear in the name is another person (e.g. SALVATORE CHERCHI -> SALVATORE CICU).
        tokens = set(normalize_name(name).split())
        uris = [u for u in uris if any(set(sk) <= tokens for sk in self.persons[u]["_surname_keys"])]
        if len(uris) == 1:
            return uris, "fuzzy"
        return [], "none"


# --------------------------------------------------------------------------- #
# Applying links to parsed items
# --------------------------------------------------------------------------- #


def link_items(items: list[dict], family: str, date: int | None, roster: Roster | None) -> dict:
    """Fills speaker_uri on every item; returns per-sitting linking stats."""
    stats = {"speech_items": 0, "linked_items": 0, "methods": {}, "unresolved": {}}
    resolved: dict[int, tuple[list[str], str]] = {}

    for item in items:
        speaker: SpeakerInfo | None = item.get("_speaker")
        if speaker is None or item["type"] != "text":
            item["speaker_uri"] = ["none"]
            continue
        sid = id(speaker)
        if sid not in resolved:
            resolved[sid] = _resolve_speaker(speaker, family, date, roster)
            uris, method = resolved[sid]
            stats["methods"][method] = stats["methods"].get(method, 0) + 1
            if not uris and not GENERIC_SPEAKER.match(speaker.name or ""):
                stats["unresolved"][speaker.label] = stats["unresolved"].get(speaker.label, 0) + 1
        uris, _ = resolved[sid]
        item["speaker_uri"] = uris or ["none"]
        stats["speech_items"] += 1
        stats["linked_items"] += 1 if uris else 0
    return stats


def _resolve_speaker(speaker: SpeakerInfo, family: str, date, roster: Roster | None) -> tuple[list[str], str]:
    if speaker.person_id:
        return [PERSON_URI_PREFIX + speaker.person_id], "idPersona"
    if GENERIC_SPEAKER.match(speaker.name or ""):
        return [], "generic"
    if roster is None:
        return [], "none"
    if family == "A" and speaker.is_chair:
        return [], "chair-unknown"  # the chair is always linked in family A; no name to match
    if speaker.is_chair:
        if not speaker.chair_name:
            return [], "chair-unknown"
        uris, method = roster.resolve(speaker.chair_name, date=date, chair=True)
        return uris, f"chair-{method}"
    return roster.resolve(speaker.name, anchor=speaker.anchor, role=speaker.role, date=date)


def make_speaker_check(roster: Roster | None, date: int | None):
    """Callback for the family-B parser: is this upper-case name a known speaker?"""

    def check(name: str) -> bool:
        if roster is None or len(normalize_name(name).split()) < 2:
            return False
        uris, _ = roster.resolve(name, date=date, strict=True)
        return bool(uris)

    return check
