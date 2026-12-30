"""Repair speaker attributions where the printed surname names someone else.

PLAN 1.2 C. The speaker resolution that produced `speaker_uri` in the JSON
matches a printed (OCR'd, all-caps) surname against the dati.camera registry
approximately, and sometimes lands on a *different* surname altogether:

    label COMPANS   -> pr1842 COMPAGNA   (correct: pr1844 COMPANS DI BRICHANTEAU)
    label BORSARELLI-> pr1239 BOSELLI    (correct: pr1231 BORSARELLI DI RIFREDDO)
    label NITTI     -> p14140 TOGLIATTI  (correct: p28250 NITTI)

These are fuzzy-match failures, not namesake collisions, and they are cheap to
detect without trusting the mandate register as ground truth: the printed name
matches a registry surname *verbatim*, and that persona held office on the
sitting date while the assigned one's name is nowhere in the label.

The mandate register is used only as a tie-breaker among verbatim matches --
never to withhold an attribution. An audit of the alternative (constraining
resolution by mandate, PLAN 1.2 C.1 as originally drafted) showed it would
repair ~500 blocks while stripping ~9,500 correct ones: the Kingdom-era
register does not record royal commissioners, and several deputies who plainly
spoke are missing from it entirely.

Build the changelog (writes `speaker_uri_corrections.json` and the report
under `internal-validation/`), then apply it to the JSON:

    python -m convert.respeaker
    python -m convert.respeaker --write-json --apply

The JSON and the TEI must state the same data -- the TEI only expresses it
with additional structure -- so the corrections are written into
`speeches-json` itself, not merely into the converter. `convert.__main__`
applies the same changelog anyway, which is a no-op on corrected JSON; it is
there so that JSON added or re-extracted later is corrected too.

`speaker_uri_corrections.json` is cumulative and merged, never replaced: once
the corrections are in the JSON a fresh scan finds nothing left to fix, so an
overwriting build would be the run that erased the record of its own work.
"""
from __future__ import annotations

import glob
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CORRECTIONS = os.path.join(ROOT, "speaker_uri_corrections.json")
PERSONA_NS = "http://dati.camera.it/ocd/persona.rdf/"

# Years of tolerance on a mandate period; a legislature's last sittings can
# fall just after the recorded end date. Same constant as `audit_persons`.
SLACK = 1

# Words that appear in a speaker label as office or procedural vocabulary, not
# as a name. A token in this set is never taken for a printed surname -- some
# of them (GUERRA, MARINA, PACE, CONTI) really are surnames in the registry,
# which is exactly why they have to be excluded here.
STOP = {
    "PRESIDENTE", "PRESIDENZA", "MINISTRO", "MINISTRI", "MINISTERO", "CONSIGLIO",
    "RELATORE", "SEGRETARIO", "SOTTOSEGRETARIO", "COMMISSARIO", "REGIO", "REGIA",
    "DEPUTATO", "DEPUTATI", "QUESTORE", "ONOREVOLE", "SENATORE", "CAMERA",
    "GRAZIA", "GIUSTIZIA", "FINANZE", "TESORO", "INTERNO", "INTERNI", "GUERRA",
    "MARINA", "MARINERIA", "ESTERI", "AFFARI", "LAVORI", "PUBBLICI", "PUBBLICA",
    "AGRICOLTURA", "COMMERCIO", "INDUSTRIA", "ISTRUZIONE", "POSTE", "TELEGRAFI",
    "COLONIE", "TRASPORTI", "LAVORO", "PREVIDENZA", "SOCIALE", "STATO",
    "UFFICIO", "UFFICI", "GIUNTA", "COMMISSIONE", "VOCI", "VOCE", "ALTRI",
    "DELLA", "DELLE", "DELLO", "DEGLI", "DELL", "PER", "PEL", "DEI",
    "DEL", "GLI", "LE", "LA", "IL", "ED", "E", "IN",
}

# How far into the label a printed surname is looked for. The speaker line puts
# the name first ("BORSARELLI, sottosegretario di Stato..."); allowing a wider
# window would let a surname mentioned inside an OCR-runaway label (whole
# sentences occasionally end up in the speaker field) override the attribution.
NAME_WINDOW = 2


def norm(s: str | None) -> str:
    """Fold to unaccented uppercase words: "D'Ondes Reggio" -> "D ONDES REGGIO"."""
    s = unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^A-Za-z ]+", " ", s.upper()).split())


def _squash(s: str) -> str:
    """Normalise away the two ways the same name gets written differently.

    Word boundaries (OCR space splits: CANE GALLO == CANEGALLO) and the
    positional J of 19th-century Italian spelling, which the printed page and
    the modern registry disagree about: GIOJA/GIOIA, PISTOJA/PISTOIA,
    FABRIZJ/FABRIZI are one name each, not two.
    """
    return s.replace(" ", "").replace("J", "I")


def _same_name(a: str, b: str) -> bool:
    """Two squashed names that are the same name differently written.

    Covers OCR space splits (CANE GALLO / CANEGALLO) and labels that abbreviate
    a compound registry surname to its head (BONCOMPAGNI for BON COMPAGNI DI
    MOMBELLO). The length floor keeps a short surname from matching inside an
    unrelated longer one -- ARA inside BARBAVARA.
    """
    if not a or not b:
        return False
    if a == b:
        return True
    lo, hi = (a, b) if len(a) <= len(b) else (b, a)
    return len(lo) >= 5 and (hi.startswith(lo) or lo in hi)


def key(label: str, old_pid: str, year: int) -> str:
    return f"{norm(label)}|{old_pid}|{year}"


def person_id(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# Applying the table (used by the converter)
# ---------------------------------------------------------------------------

def load_entries(path: str = CORRECTIONS) -> dict[str, dict]:
    """Load the correction changelog; an absent file simply means no corrections.

    Each entry records the target URI plus what it replaced and how many blocks
    it covered, so the record survives being applied: once the corrections are
    written into the JSON a fresh scan finds nothing left to fix, and without
    the stored counts the changelog would rebuild itself empty.
    """
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh).get("corrections", {})
    # tolerate the original flat "key -> uri" form
    return {k: (v if isinstance(v, dict) else {"to": v}) for k, v in raw.items()}


def load_corrections(path: str = CORRECTIONS) -> dict[str, str]:
    """The changelog reduced to the key -> target-URI map the converter applies."""
    return {k: e["to"] for k, e in load_entries(path).items() if e.get("to")}


def apply_corrections(blocks: list[dict], year: int,
                      table: dict[str, str]) -> int:
    """Rewrite `speaker_uri` in place where the table has an entry. Returns count.

    Idempotent: the key carries the *assigned* person id, so a block already
    corrected no longer matches. `--apply` writes the corrections into the JSON
    and the conversion applies the same table again, which is then a no-op --
    it stays in the pipeline so that JSON added or re-extracted later is
    corrected too.
    """
    if not table:
        return 0
    n = 0
    for b in blocks:
        uris = [u for u in (b.get("speaker_uri") or []) if u and u != "none"]
        if len(uris) != 1:
            continue
        new = table.get(key(b.get("speaker") or "", person_id(uris[0]), year))
        if new:
            b["speaker_uri"] = [new]
            n += 1
    return n


def write_json(json_dir: str, table: dict[str, str], apply: bool = False):
    """Apply the table to the JSON itself. Returns (blocks, files) changed.

    The TEI is derived from this JSON, so the two must not disagree: a
    correction that lives only in the converter would make the JSON say one
    thing and the corpus another. Dry-run by default, like `convert.nonspeech`.
    """
    n_blocks = n_files = 0
    for path in sorted(glob.glob(os.path.join(json_dir, "*.json"))):
        year = int(os.path.basename(path)[:-len(".json")].rsplit("-", 1)[1][:4])
        try:
            with open(path, encoding="utf-8") as fh:
                blocks = json.load(fh)
        except (ValueError, OSError):
            continue
        n = apply_corrections(blocks, year, table)
        if not n:
            continue
        n_blocks += n
        n_files += 1
        if apply:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(blocks, fh, ensure_ascii=False, indent=4)
    return n_blocks, n_files


# ---------------------------------------------------------------------------
# Building the table
# ---------------------------------------------------------------------------

class Registry:
    """dati.camera surnames indexed for verbatim lookup, plus mandate periods."""

    def __init__(self, persons: dict, mandates: dict):
        self.surname = {u: norm(r.get("cognome")) for u, r in persons.items()}
        self.forename = {u: norm(r.get("nome")) for u, r in persons.items()}
        self.mandates = mandates
        self.by_first_token: dict[str, list[str]] = defaultdict(list)
        self.by_full: dict[str, list[str]] = defaultdict(list)
        for uri, sn in self.surname.items():
            if not sn:
                continue
            self.by_full[sn].append(uri)
            head = sn.split()[0]
            if len(head) > 3 and head not in STOP:
                self.by_first_token[head].append(uri)

    def is_surname_token(self, tok: str) -> bool:
        return tok in self.by_first_token

    def in_office(self, uri: str, year: int) -> bool:
        return any(a - SLACK <= year <= b + SLACK
                   for a, b in self.mandates.get(uri, ()))


def _candidates(reg: Registry, ltoks: list[str], year: int,
                exclude: str, assigned_squashed: str) -> set[str]:
    """Registry personas whose surname is printed verbatim and who held office.

    Only the FIRST printed surname is ever consulted. A speaker label that
    lists several names is a multi-signatory motion or interpellation
    ("AGNINI, TURATI, FERRI e ZAVATTARI"), which by the first-signatory
    convention belongs to the name at the head of the list; a later signatory
    must never take the attribution, not even when the first one has no
    persona holding office that day. In that case the search returns nothing
    and the existing attribution stands.

    Positions before the first surname are skipped rather than failed: the
    label often opens with a forename or an honorific ("VINCENZO RICCI",
    "COMMENDATORE RATTAZZI"), which is not another signatory.
    """
    for i, tok in enumerate(ltoks[:NAME_WINDOW]):
        if tok in STOP or not reg.is_surname_token(tok):
            continue
        out: set[str] = set()
        for uri in reg.by_first_token.get(tok, ()):
            if uri != exclude and reg.in_office(uri, year):
                out.add(uri)
        if i + 1 < len(ltoks):
            for uri in reg.by_full.get(f"{tok} {ltoks[i+1]}", ()):
                if uri != exclude and reg.in_office(uri, year):
                    out.add(uri)
        # a persona whose surname is merely another spelling of the assigned
        # one is not a correction
        return {u for u in out
                if not _same_name(assigned_squashed, _squash(reg.surname[u]))}
    return set()


def classify(reg: Registry, label: str, uri: str, year: int):
    """Return (verdict, replacement_uri_or_candidates).

    verdicts: consistent | variant | role-only | fixed | ambiguous | no-candidate
    """
    assigned = reg.surname.get(uri)
    if not assigned:
        return "no-registry-surname", None
    nl = norm(label)
    ltoks = nl.split()
    if not ltoks:
        return "role-only", None

    # 1. the assigned surname is printed -> the attribution agrees with the page
    atoks = [t for t in assigned.split() if len(t) > 3] or assigned.split()
    if any(t in ltoks for t in atoks):
        return "consistent", None

    # 2. ... or it is printed with different word boundaries (OCR space splits,
    #    "BON COMPAGNI"/"BONCOMPAGNI"), or the label abbreviates a compound
    #    surname to its head. Both are the same person; leave them alone.
    head = _squash(" ".join(ltoks[:NAME_WINDOW]))
    asq = _squash(assigned)
    if _same_name(asq, head) or _same_name(asq, _squash(ltoks[0])):
        return "variant", None

    # 3. no surname printed at all -> a role-only label ("MINISTRO PER LE
    #    FINANZE"), resolved from the office and verified separately.
    if not any(reg.is_surname_token(t) for t in ltoks if t not in STOP):
        return "role-only", None

    cands = _candidates(reg, ltoks, year, exclude=uri, assigned_squashed=asq)
    if len(cands) == 1:
        return "fixed", next(iter(cands))
    if len(cands) > 1:
        return "ambiguous", sorted(cands)
    return "no-candidate", None


def build(json_dir: str, persons_cache: str, mandates_cache: str):
    with open(persons_cache, encoding="utf-8") as fh:
        persons = json.load(fh)
    with open(mandates_cache, encoding="utf-8") as fh:
        mandates = json.load(fh)
    reg = Registry(persons, mandates)

    table: dict[str, str] = {}
    stats = Counter()
    # blocks per correction, keyed exactly as the table is -- the year has to be
    # part of the key, or a label recurring over several years would report each
    # year's correction with the total across all of them
    detail = Counter()          # '<label>|<old id>|<year>' -> blocks
    unresolved = Counter()      # (label, old) -> blocks, for the report
    ambiguous = Counter()
    # PLAN 1.2 D evidence: role-only labels are resolved from the office, so
    # the checks are that a sitting has one chair and that whoever a role
    # label resolves to actually held office that day.
    chairs_per_sitting = Counter()
    role_out_of_office = Counter()
    chair_by_year: dict[int, Counter] = defaultdict(Counter)

    for path in sorted(glob.glob(os.path.join(json_dir, "*.json"))):
        year = int(os.path.basename(path)[:-len(".json")].rsplit("-", 1)[1][:4])
        try:
            with open(path, encoding="utf-8") as fh:
                blocks = json.load(fh)
        except (ValueError, OSError):
            continue
        chairs: set[str] = set()
        for b in blocks:
            uris = [u for u in (b.get("speaker_uri") or []) if u and u != "none"]
            if len(uris) != 1:
                continue
            uri, label = uris[0], (b.get("speaker") or "")
            verdict, extra = classify(reg, label, uri, year)
            stats[verdict] += 1
            if verdict == "role-only":
                if not reg.in_office(uri, year):
                    role_out_of_office[norm(label)[:40]] += 1
                if norm(label) in ("PRESIDENTE", "IL PRESIDENTE"):
                    chairs.add(uri)
                    chair_by_year[year][uri] += 1
            if verdict == "fixed":
                new = str(extra)
                k = key(label, person_id(uri), year)
                table[k] = new
                detail[k] += 1
            elif verdict == "ambiguous":
                ambiguous[(norm(label)[:60], person_id(uri),
                           " ".join(person_id(c) for c in extra or ()))] += 1
            elif verdict == "no-candidate":
                unresolved[(norm(label)[:60], person_id(uri),
                            reg.surname[uri])] += 1
        chairs_per_sitting[len(chairs)] += 1
    roles = {"chairs_per_sitting": chairs_per_sitting,
             "out_of_office": role_out_of_office,
             "chair_by_year": chair_by_year}
    return reg, table, stats, detail, unresolved, ambiguous, roles


REPORT = os.path.join(ROOT, "internal-validation", "speaker-resolution-fixes.md")
TSV = os.path.join(ROOT, "internal-validation", "speaker-resolution-fixes.tsv")


def write_report(stats, entries, unresolved, ambiguous, roles, reg):
    """Write the report. The corrections come from the cumulative changelog,
    the census from the current state of the JSON -- once the corrections have
    been written into it, the census shows nothing left to fix while the
    changelog still records what was done."""
    total = sum(stats.values())
    ranked = sorted(entries.items(), key=lambda kv: -kv[1].get("blocks", 0))
    fixed_blocks = sum(e.get("blocks", 0) for e in entries.values())
    with open(TSV, "w", encoding="utf-8") as fh:
        fh.write("blocks\tlabel\told_id\told_surname\tnew_id\tnew_surname\n")
        for k, e in ranked:
            lab, old, _year = k.rsplit("|", 2)
            fh.write(f"{e.get('blocks', 0)}\t{lab}\t{old}\t{e.get('from_name','')}"
                     f"\t{person_id(e['to'])}\t{e.get('to_name','')}\n")

    lines = [
        "# Speaker-resolution fixes — printed surname vs assigned persona (PLAN 1.2 C)",
        "",
        "**Tool:** `python -m convert.respeaker` · "
        "**Table:** `speaker_uri_corrections.json` · "
        "**Machine-readable:** `speaker-resolution-fixes.tsv`",
        "",
        "## Why not the mandate constraint",
        "",
        "The original 1.2 C proposed constraining speaker resolution by the",
        "dati.camera mandate register. Measured on the corpus, that rule repairs",
        "511 blocks and withholds `@who` from 9,500 more, most of them correct:",
        "the Kingdom-era register does not record royal commissioners",
        "(`DI PETTINENGO COMMISSARIO REGIO`, `DI CORTANZONE COMMISSARIO REGIO`),",
        "and the audit's own flagship cases are unfixable by it — neither AURITI",
        "namesake was in office in 1880-82, SCALINI's 1911-13 speeches postdate",
        "both namesakes, and the 1914-21 PALLASTRELLI is absent from the registry.",
        "A further 15,318 flagged blocks sit only 1-2 years outside a mandate,",
        "i.e. legislature-edge noise. The register is therefore used here only as",
        "a tie-breaker, never as grounds for dropping an attribution.",
        "",
        "## The rule applied instead",
        "",
        "A block is corrected when **all** of the following hold:",
        "",
        "1. the assigned persona's registry surname does not appear in the",
        "   printed label, in any word segmentation (`CANE GALLO` == `CANEGALLO`,",
        "   `BONCOMPAGNI` == `BON COMPAGNI DI MOMBELLO` are left alone) and under",
        "   either spelling of the positional J (`GIOJA` == `GIOIA`, `PISTOJA` ==",
        "   `PISTOIA`, `FABRIZJ` == `FABRIZI`);",
        f"2. a registry surname is printed within the first {NAME_WINDOW} tokens of",
        "   the label (office vocabulary excluded — `GUERRA`, `MARINA`, `PACE`",
        "   are surnames as well as ministries);",
        "3. **exactly one** persona carries that surname verbatim and held a",
        f"   mandate or government office on the sitting date (±{SLACK} year).",
        "",
        "Only the **first** printed surname is ever consulted — this is the",
        "multi-surname sub-case of 1.2 C. A label listing several names is a",
        "motion or interpellation signed by all of them and belongs to the one",
        "at the head of the list, so a later signatory never takes the",
        "attribution, not even when the first name has no persona holding office",
        "that day: `AGNINI, TURATI, FERRI e ZAVATTARI` must not become Turati's",
        "merely because Gregorio Agnini is missing from the registry. The search",
        "then returns nothing and the existing attribution stands. Positions",
        "*before* the first surname are skipped rather than failed, since the",
        "label often opens with a forename or an honorific (`VINCENZO RICCI`,",
        "`COMMENDATORE RATTAZZI`).",
        "",
        "## Result",
        "",
        "| class | blocks |",
        "|---|---:|",
    ]
    for k in ("consistent", "variant", "role-only", "fixed", "ambiguous",
              "no-candidate", "no-registry-surname"):
        lines.append(f"| {k} | {stats.get(k, 0):,} |")
    lines += [
        f"| **total single-URI blocks** | **{total:,}** |",
        "",
        f"**{fixed_blocks:,} blocks reattributed via {len(entries):,} "
        "(label, persona, year) keys.** The corrections are written into",
        "`speeches-json` *and* carried by the converter, so the two formats",
        "state the same attributions; the census above is of the JSON as it now",
        "stands, which is why `fixed` reads "
        f"{stats.get('fixed', 0):,} once they have been applied.",
        "",
        "## Largest corrections",
        "",
        "| blocks | printed label | was | now |",
        "|---:|---|---|---|",
    ]
    for k, e in ranked[:30]:
        lab, old, _y = k.rsplit("|", 2)
        lines.append(f"| {e.get('blocks', 0):,} | `{lab}` | "
                     f"{old} {(e.get('from_name') or '').title()} | "
                     f"{person_id(e['to'])} {(e.get('to_name') or '').title()} |")
    lines += [
        "",
        "## Left alone — printed surname has no in-office holder",
        "",
        "Mostly OCR variants of the assigned name (which are correct) and",
        "deputies missing from the registry: `AGNINI` is Gregorio Agnini,",
        "deputy 1890-1924, for whom dati.camera holds no persona in our set, so",
        "there is nothing to reattribute to.",
        "",
        "| blocks | printed label | assigned |",
        "|---:|---|---|",
    ]
    for (lab, o, sn), c in unresolved.most_common(20):
        lines.append(f"| {c:,} | `{lab}` | {o} {sn.title()} |")
    lines += [
        "",
        "## Left alone — several in-office holders of the printed surname",
        "",
        "| blocks | printed label | assigned | candidates |",
        "|---:|---|---|---|",
    ]
    for (lab, o, cands), c in ambiguous.most_common(15):
        lines.append(f"| {c:,} | `{lab}` | {o} | {cands} |")

    # ---- PLAN 1.2 D ------------------------------------------------------
    chairs = roles["chairs_per_sitting"]
    ooo = roles["out_of_office"]
    by_year = roles["chair_by_year"]
    lines += [
        "",
        "## Role-only labels (PLAN 1.2 D) — verified, no change needed",
        "",
        f"{stats.get('role-only', 0):,} blocks carry a label that names an office "
        "rather than a person",
        "(`PRESIDENTE`, `MINISTRO PER LE FINANZE`, `IL RELATORE`). They were",
        "resolved to a persona during transcription, from the office and the",
        "date, and two independent checks say that resolution is sound.",
        "",
        "**One chair per sitting.** Distinct personas behind `PRESIDENTE` /",
        "`IL PRESIDENTE` within a single sitting file:",
        "",
        "| distinct personas | sittings |",
        "|---:|---:|",
    ]
    for k in sorted(chairs):
        lines.append(f"| {k} | {chairs[k]:,} |")
    lines += [
        "",
        "**Whoever a role label resolves to held office that day.** "
        f"{sum(ooo.values()):,} of {stats.get('role-only', 0):,} role-only blocks "
        "resolve to a persona outside every mandate and government office the",
        "registry records for them.",
        "",
        "**And it is the right person.** The personas behind `PRESIDENTE`, "
        "sampled every tenth year, are the men who actually chaired that year —",
        "the Chamber President and the vice-presidents who sat in for him "
        "(Lanza 1868, Farini 1878, Biancheri 1888 and 1898, Marcora 1908,",
        "Casertano 1928, Ciano 1938; 1848, the Chamber's first year, ran through",
        "several presidents):",
        "",
        "| year | blocks | personas | most frequent |",
        "|---:|---:|---:|---|",
    ]
    for y in sorted(by_year)[::10]:
        cnt = by_year[y]
        tot_y = sum(cnt.values())
        top = " · ".join(f"{reg.surname[u].title()} {n * 100 // tot_y}%"
                         for u, n in cnt.most_common(3))
        lines.append(f"| {y} | {tot_y:,} | {len(cnt)} | {top} |")
    lines.append("")
    with open(REPORT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="convert.respeaker")
    ap.add_argument("--json-dir", default=os.path.join(ROOT, "speeches-json"))
    ap.add_argument("--camera-cache",
                    default=os.path.join(ROOT, "camera_persons.cache.json"))
    ap.add_argument("--mandates-cache",
                    default=os.path.join(ROOT, "camera_mandates.cache.json"))
    ap.add_argument("--out", default=CORRECTIONS)
    ap.add_argument("--dry-run", action="store_true",
                    help="print the census, write nothing")
    ap.add_argument("--write-json", action="store_true",
                    help="also apply the corrections to speeches-json itself, "
                         "so the JSON and the TEI carry the same attributions "
                         "(dry-run unless --apply is given as well)")
    ap.add_argument("--apply", action="store_true",
                    help="with --write-json, rewrite the JSON files in place")
    args = ap.parse_args(argv)

    reg, table, stats, detail, unresolved, ambiguous, roles = build(
        args.json_dir, args.camera_cache, args.mandates_cache)

    total = sum(stats.values())
    print(f"[respeaker] {total:,} single-URI blocks")
    for k, v in stats.most_common():
        print(f"  {k:22s} {v:9,}")
    print(f"  -> {sum(detail.values()):,} blocks newly correctable "
          f"via {len(table):,} keys")

    # The changelog is cumulative. Once the corrections are in the JSON a fresh
    # scan finds nothing, so overwriting here would erase the record of every
    # correction already made -- the run that applied them would be the run
    # that forgot them.
    entries = load_entries(args.out)
    for k, uri in table.items():
        _lab, old, _y = k.rsplit("|", 2)
        entries[k] = {
            "to": uri,
            "blocks": detail[k],
            "from_name": reg.surname.get(f"{PERSONA_NS}{old}", ""),
            "to_name": reg.surname.get(uri, ""),
        }
    print(f"  changelog: {len(entries):,} corrections "
          f"({len(table):,} from this run)")
    if args.dry_run:
        return
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"_doc": "PLAN 1.2 C -- cumulative record of speaker "
                           "reattributions, see internal-validation/"
                           "speaker-resolution-fixes.md. Key is "
                           "'<normalised label>|<assigned person id>|<year>'. "
                           "Applied to speeches-json (--write-json --apply) "
                           "and re-applied at conversion time, which is a "
                           "no-op on already-corrected JSON.",
                   "corrections": entries}, fh, ensure_ascii=False, indent=1,
                  sort_keys=True)
    write_report(stats, entries, unresolved, ambiguous, roles, reg)
    print(f"[write] {args.out}")
    print(f"[write] {REPORT}")

    if args.write_json:
        nb, nf = write_json(args.json_dir,
                            {k: e["to"] for k, e in entries.items()},
                            apply=args.apply)
        verb = "rewrote" if args.apply else "would rewrite"
        print(f"[json] {verb} {nb:,} blocks in {nf:,} files"
              f"{'' if args.apply else '  (pass --apply to write)'}")


if __name__ == "__main__":
    main()
