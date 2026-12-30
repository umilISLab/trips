"""Regenerate speeches_stats.md: processed counts by legislature.

Inputs (paths relative to the project root):

  speeches-json/            Kingdom, Consulta Nazionale, Assemblea Costituente
                            (1848-1948), files named {seduta}-{YYYYMMDD}.json;
                            legislature looked up in convocations_merged.csv,
                            DC00_* (Camera dei Fasci) files -> regno_30.
  SemParlIT_leg01-12.zip    Republic, Legislatures I-XII and XIII-XIX
  SemParlIT_leg13-19.zip    (1948-2026), members named s{LL}{NNNN}-{YYYYMMDD}.json,
                            read straight from the archives; legislature
                            repubblica_{NN} taken from the file name.

The counting rules reproduce, cell for cell, the table generated in July 2026
for the 1848-1948 corpus (whose generator was not kept): the word regex, the
speech definition, the anonymous-voice rule and the largest-remainder rounding
of the three speaker-assignment shares were all reverse-engineered from it and
checked against every row.

Usage:  python speeches_stats.py [--out speeches_stats.md] [--workers N]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import zipfile
from collections import Counter
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.abspath(__file__))
JSON_DIR = os.path.join(ROOT, "speeches-json")
CSV_PATH = os.path.join(ROOT, "convocations_merged.csv")
ZIPS = [os.path.join(ROOT, "SemParlIT_leg01-12.zip"),
        os.path.join(ROOT, "SemParlIT_leg13-19.zip")]

TYPES = ["text", "page-header", "section-header", "note", "table", "footnote"]
WORD = re.compile(r"\w+(?:['’]\w+)*")            # keeps internal apostrophes
# s{LL}{NNNN} (legislature, sitting number); a sitting without number keeps its seduta id s{LL}_{N}
ZIP_NAME = re.compile(r"(?:^|/)(?P<sid>s(?P<leg>\d{2})(?:\d{4}|_\d+))-(?P<date>\d{8})\.json$")

# --- anonymous / collective voices --------------------------------------------
# A speaker label that does not name a person: VOCI, UNA VOCE, UN DEPUTATO,
# ALCUNI DEPUTATI, "X ED ALTRI DEPUTATI", NESSUNO, ... Applied only to blocks
# that carry no person URI.
_VOC = re.compile(r"\bVOC[EI]\b")
_QUANT = (r"(?:UN|UN ALTRO|ALTRO|STESSO|ALCUNI|MOLTI|ALTRI|VARI|VARII|PARECCHI|"
          r"TUTTI I|I|DIVERSI|MOLTISSIMI|NUMEROSI|DUE|TRE|QUALCHE)")
_QDEP = re.compile(r"\b" + _QUANT + r"\s+DEPUTAT[OI]\b(.*)$")
_BARE_DEPUTATI = re.compile(r"^DEPUTATI\b(.*)$")
_PREP = {"A", "AL", "ALLA", "ALLE", "AGLI", "ALL'", "DI", "DA", "DAL", "DALLA", "DALL'",
         "DEL", "DELLA", "DELL'", "DEI", "DEGLI", "IN", "SU", "SUL", "SUI"}
_ANON_LABELS = {"NESSUNO", "UN'ALTRA", "ALCUNI ALTRI", "CAMERA DEI DEPUTATI"}


def _names_follow(rest: str) -> bool:
    """True when DEPUTATI is followed by a name list ("DEPUTATI PEPE E PLEBANO")
    rather than a locative ("DEPUTATI ALLA NAZIONE", "... DI BOLOGNA")."""
    m = re.match(r"([^\W\d_]+'?)", rest.strip())
    return bool(m) and m.group(1) not in _PREP


def is_anonymous(label: str) -> bool:
    s = re.sub(r"\s+", " ", label.replace("*", "")).strip()
    if _VOC.search(s):
        return True
    if "PRESIDENTE" in s:            # "UN DEPUTATO AL PRESIDENTE", "PRESIDENTE CAMERA DEPUTATI"
        return False
    if s in _ANON_LABELS:
        return True
    m = _QDEP.search(s)
    if m and not ("DEPUTATI" in s and _names_follow(m.group(1))):
        return True
    m = _BARE_DEPUTATI.match(s)
    return bool(m) and not _names_follow(m.group(1))


# --- per-file counting ----------------------------------------------------------
def count_blocks(blocks: list) -> dict:
    types = Counter()
    words_total = words_speech = 0
    unique = multiple = unresolved = 0
    for b in blocks:
        t = b.get("type")
        types[t] += 1
        content = b.get("content")
        content = content if isinstance(content, str) else ""
        n_words = len(WORD.findall(content))
        words_total += n_words
        if t != "text" or not content.strip():
            continue
        label = (b.get("speaker") or "").strip()
        if not label or label.lower() == "none":
            continue                                   # narration
        uris = b.get("speaker_uri")
        uris = uris if isinstance(uris, list) else [uris]
        uris = [u for u in uris if u and u != "none"]
        if not uris and is_anonymous(label):
            continue                                   # anonymous / collective voice
        words_speech += n_words
        if len(uris) == 1:
            unique += 1
        elif uris:
            multiple += 1
        else:
            unresolved += 1
    return {"types": types, "words_total": words_total, "words_speech": words_speech,
            "unique": unique, "multiple": multiple, "unresolved": unresolved}


_LEGS: dict[str, str] = {}
_ZF: dict[str, zipfile.ZipFile] = {}


def dir_sid(name: str) -> str:
    """Seduta id of a speeches-json file: 'sr01001-18480508.json' -> 'sr01001'."""
    return name[:-len(".json")].rsplit("-", 1)[0]


def _init(legs: dict[str, str]) -> None:
    global _LEGS
    _LEGS = legs


def work(task: tuple[str, str]) -> tuple[str, dict]:
    kind, ref = task
    if kind == "dir":
        sid = dir_sid(ref)
        leg = _LEGS.get(sid) or ("regno_30" if sid.startswith("DC") else None)
        if leg is None:
            raise ValueError(f"no legislature for {ref}")
        with open(os.path.join(JSON_DIR, ref), encoding="utf-8") as fh:
            blocks = json.load(fh)
    else:
        zpath, member = ref.split("::", 1)
        m = ZIP_NAME.search(member)
        if m is None:
            raise ValueError(f"unexpected member name {member}")
        leg = "repubblica_" + m.group("leg")
        if zpath not in _ZF:
            _ZF[zpath] = zipfile.ZipFile(zpath)
        with _ZF[zpath].open(member) as fh:
            blocks = json.load(fh)
    return leg, count_blocks(blocks)


def load_legislatures() -> dict[str, str]:
    out = {}
    with open(CSV_PATH, newline="", encoding="utf-8") as fh:
        for rec in csv.DictReader(fh):
            sid = rec["seduta_uri"].strip().rsplit("/", 1)[-1]
            if sid:
                out[sid] = rec["legislatura_uri"].strip().rsplit("/", 1)[-1]
    return out


def tasks() -> list[tuple[str, str]]:
    out = [("dir", f) for f in sorted(os.listdir(JSON_DIR)) if f.endswith(".json")]
    for z in ZIPS:
        with zipfile.ZipFile(z) as zf:
            for name in sorted(zf.namelist()):
                if name.endswith(".json"):
                    if not ZIP_NAME.search(name):
                        raise ValueError(f"unexpected member name {name} in {z}")
                    out.append(("zip", f"{z}::{name}"))
    return out


# --- table ----------------------------------------------------------------------
def largest_remainder(counts: list[int], decimals: int = 1) -> list[float]:
    """Percentages rounded so that they sum to exactly 100."""
    total = sum(counts)
    if not total:
        return [0.0] * len(counts)
    scale = 10 ** decimals
    raw = [100 * scale * c / total for c in counts]
    floor = [math.floor(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: floor[i] - raw[i])[:100 * scale - sum(floor)]:
        floor[i] += 1
    return [f / scale for f in floor]


def empty() -> dict:
    return {"sessions": 0, "types": Counter(), "words_total": 0, "words_speech": 0,
            "unique": 0, "multiple": 0, "unresolved": 0}


def add(acc: dict, r: dict, sessions: int = 1) -> None:
    acc["sessions"] += sessions
    acc["types"].update(r["types"])
    for k in ("words_total", "words_speech", "unique", "multiple", "unresolved"):
        acc[k] += r[k]


def row(name: str, a: dict, bold: bool = False) -> str:
    speeches = a["unique"] + a["multiple"] + a["unresolved"]
    shares = largest_remainder([a["unique"], a["multiple"], a["unresolved"]])
    cells = [name, f"{a['sessions']:,}", f"{sum(a['types'].values()):,}",
             f"{a['types']['text']:,}", f"{speeches:,}"]
    cells += [f"{a['types'][t]:,}" for t in TYPES[1:]]
    cells += [f"{p:.1f}%" for p in shares]
    cells += [f"{a['words_total']:,}", f"{a['words_speech']:,}"]
    if bold:
        cells = [f"**{c}**" for c in cells]
    return "| " + " | ".join(cells) + " |"


HEADER = """# Processed Counts By Legislature

`data-1848-1948-json.zip` covers the Kingdom (`regno_01`-`regno_30`), the Consulta Nazionale and the Assemblea Costituente. The Republic's legislatures I-XII are in `data-1948-1996-json.zip` and XIII-XIX in `data-1996-2026-json.zip`. Each session represents one processed sitting file. Legislatures XIII-XIX were extracted from HTML stenographic reports, which have no page headers. The table is generated by `speeches_stats.py`.

A speech is a `type == "text"` block with non-empty content and a speaker label (`speaker` not empty/`none`; the literal `unknown` still counts as a speaker) that names a person. Two kinds of text blocks are therefore not speeches and are excluded from the speech columns: narration (no speaker label) and anonymous/collective voices, where the transcript itself does not name a person (VOCI, UNA VOCE, UN DEPUTATO, ALCUNI DEPUTATI, ...). Both remain in the `text` column.

Speaker assignment (shares of speeches; a `speaker_uri` of `["none"]` counts as no URI). The three percentages sum to 100:

- **% unique** — exactly one person URI.
- **% multiple** — more than one candidate URI (ambiguous attribution).
- **% unresolved** — no URI due to our transcription/linking: blocks extracted with an `unknown` speaker plus printed names or roles that were not linked to a person (PRESIDENTE, unmatched surnames, non-members).

Word count uses a Unicode word-token regex over `content`, keeping internal apostrophes; words speech counts speech blocks only.

| legislature | sessions | objects | text | speeches | page-header | section-header | note | table | footnote | % unique | % multiple | % unresolved | words total | words speech |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
"""

HIST_ORDER = [f"regno_{i:02d}" for i in range(1, 31)] + ["consulta_nazionale", "costituente"]
REP_ORDER = [f"repubblica_{i:02d}" for i in range(1, 20)]


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--out", default=os.path.join(ROOT, "speeches_stats.md"))
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    args = ap.parse_args()

    legs = load_legislatures()
    per_leg: dict[str, dict] = {}
    todo = tasks()
    with Pool(args.workers, initializer=_init, initargs=(legs,)) as pool:
        for i, (leg, r) in enumerate(pool.imap_unordered(work, todo, chunksize=16), 1):
            add(per_leg.setdefault(leg, empty()), r)
            if i % 2000 == 0:
                print(f"  {i:,}/{len(todo):,} files", file=sys.stderr)

    unknown_legs = set(per_leg) - set(HIST_ORDER) - set(REP_ORDER)
    unknown_types = {t for a in per_leg.values() for t in a["types"]} - set(TYPES)
    if unknown_legs or unknown_types:
        raise SystemExit(f"unexpected legislatures {unknown_legs} or block types {unknown_types}")

    lines = [HEADER.rstrip("\n")]
    total = empty()
    for label, order in (("Subtotal 1848-1948", HIST_ORDER), ("Subtotal 1948-2026", REP_ORDER)):
        sub = empty()
        for leg in order:
            if leg in per_leg:
                lines.append(row(leg, per_leg[leg]))
                add(sub, per_leg[leg], sessions=per_leg[leg]["sessions"])
        lines.append(row(label, sub, bold=True))
        add(total, sub, sessions=sub["sessions"])
    lines.append(row("TOTAL", total, bold=True))
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"wrote {args.out}: {total['sessions']:,} sessions", file=sys.stderr)


if __name__ == "__main__":
    main()
