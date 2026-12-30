"""Extract non-speech parentheticals (stage directions) from speech text.

The stenographic record intersperses speeches with parenthesized stage
directions -- "(Applausi)", "(Ilarità -- Rumori a sinistra)" -- and editorial
remarks -- "(L'interrogante chiede la risposta scritta)". Whatever stays
inside a <seg> gets tokenized and parsed as speech, so these must move out of
the running text into <vocal>/<kinesic>/<incident>/<note> elements
(ParlaMint guidelines; cf. the classification used by ParlaMint-IT).

Recognition is deliberately high-precision: a parenthetical is extracted only
when *every* word in it belongs to a closed vocabulary of stage-direction
heads and modifiers (or it matches one of a few editorial-formula regexes).
Anything else -- ordinary parenthetical speech, bill titles, references,
OCR-mangled tails -- is left in the text untouched.

Main entry point: ``extract(text)`` -> list of parts, where each part is
    ("text", str)                          -- running speech, keep in <seg>
    ("stage", element, type_, desc, raw)   -- extracted stage direction:
        element in {"vocal", "kinesic", "incident", "note"};
        type_ is the @type value (None for plain notes);
        desc is the human-readable description (parens stripped);
        raw is the original parenthetical including parens.
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

# Head words: their presence makes a phrase a stage direction, and decides the
# TEI element and @type. Keys are lowercased tokens (trailing "!" significant:
# exclamations qualify only when actually exclaimed).
HEADS = {
    # -- kinesic ------------------------------------------------------------
    "applausi": ("kinesic", "applause"),
    "applauso": ("kinesic", "applause"),
    "segni": ("kinesic", "gesture"),
    "segno": ("kinesic", "gesture"),
    "movimenti": ("kinesic", "gesture"),
    "movimento": ("kinesic", "gesture"),
    "accenna": ("kinesic", "gesture"),
    "accennando": ("kinesic", "gesture"),
    # -- vocal --------------------------------------------------------------
    "ilarità": ("vocal", "laughter"),
    "ilarita": ("vocal", "laughter"),
    "ilaria": ("vocal", "laughter"),      # frequent OCR error for "ilarità"
    "risa": ("vocal", "laughter"),
    "risate": ("vocal", "laughter"),
    "ride": ("vocal", "laughter"),        # "si ride"
    "ridono": ("vocal", "laughter"),
    "ridendo": ("vocal", "laughter"),
    "rumori": ("vocal", "noise"),
    "rumore": ("vocal", "noise"),
    "mormorio": ("vocal", "murmuring"),
    "mormorii": ("vocal", "murmuring"),
    "mormorìo": ("vocal", "murmuring"),
    # brusio -> noise per the ParlaMint-IT mapping (Agnoloni et al. 2022, §4)
    "brusio": ("vocal", "noise"),
    "brusìo": ("vocal", "noise"),
    "bisbiglio": ("vocal", "murmuring"),
    "bisbigli": ("vocal", "murmuring"),
    "susurro": ("vocal", "murmuring"),
    "sussurro": ("vocal", "murmuring"),
    "susurri": ("vocal", "murmuring"),
    "sussurri": ("vocal", "murmuring"),
    "commenti": ("vocal", "speaking"),
    "comenti": ("vocal", "speaking"),     # OCR variant
    "conversazioni": ("vocal", "speaking"),
    "conversazione": ("vocal", "speaking"),
    "interruzioni": ("vocal", "interruption"),
    "interruzione": ("vocal", "interruption"),
    "approvazioni": ("vocal", "shouting"),
    "approvazione": ("vocal", "shouting"),
    "proteste": ("vocal", "shouting"),
    "grida": ("vocal", "shouting"),
    "richiami": ("vocal", "shouting"),
    "esclamazioni": ("vocal", "shouting"),
    "denegazioni": ("vocal", "shouting"),
    "voci": ("vocal", "shouting"),
    "acclamazioni": ("vocal", "shouting"),
    "acclamazione": ("vocal", "shouting"),
    "congratulazioni": ("vocal", "shouting"),
    "sensazione": ("vocal", "noise"),
    "agitazione": ("vocal", "noise"),
    "tumulto": ("vocal", "noise"),
    # exclamations from the floor (bang required)
    "bene!": ("vocal", "shouting"),
    "benissimo!": ("vocal", "shouting"),
    "bravo!": ("vocal", "shouting"),
    "brava!": ("vocal", "shouting"),
    "bravi!": ("vocal", "shouting"),
    "oh!": ("vocal", "shouting"),
    "ooh!": ("vocal", "shouting"),
    "oooh!": ("vocal", "shouting"),
    "ah!": ("vocal", "shouting"),
    "eh!": ("vocal", "shouting"),
    "uh!": ("vocal", "shouting"),
    "basta!": ("vocal", "shouting"),
    "no!": ("vocal", "shouting"),
    "sì!": ("vocal", "shouting"),
    "si!": ("vocal", "shouting"),
    "vero!": ("vocal", "shouting"),       # "È vero!"
    "voti!": ("vocal", "shouting"),       # "Ai voti! ai voti!"
    "parli!": ("vocal", "shouting"),
    # -- incident -----------------------------------------------------------
    "pausa": ("incident", "pause"),
}

# element/type priority when a phrase mixes heads of different classes
_PRIORITY = [
    ("kinesic", "applause"), ("vocal", "interruption"), ("vocal", "laughter"),
    ("vocal", "shouting"), ("vocal", "speaking"), ("vocal", "murmuring"),
    ("vocal", "noise"), ("kinesic", "gesture"), ("incident", "pause"),
]

# Non-head words allowed inside a stage-direction phrase: intensity/manner
# modifiers, directional complements and function words. A phrase whose every
# token is in HEADS|SUPPORT (with >=1 head) qualifies.
SUPPORT = set("""
vivi vive viva vivo vivissimi vivissime vivissima vivissimo
prolungati prolungate prolungata prolungato generale generali
nuovi nuove nuova nuovo animati animate animatissimi animata
ripetuti ripetute reiterati reiterate insistenti fragorosi fragorose
clamorosi clamorose calorosi calorose entusiastici unanimi
diversi diverse forti forte lunghi lunghe vari varie vario
ironici ironiche ironico ironica rinnovati rinnovate
a ad al all alla alle ai agli d di da dai dal dalla dalle
del dei degli della delle e ed in su sui sulla l la le lo gli un una
per fra tra si
estrema sinistra destra centro banchi banco tribuna tribune
settori parte aula
molti alcuni parecchi tutti tutta
attenzione assenso adesione dissenso diniego impazienza sorpresa
stupore sdegno approvazioni denegazione incredulità
senso
è
""".split())

# Narrative stage directions: "(I senatori ed i deputati si rizzano ... fra
# applausi e acclamazioni)". Recognized when a part opens with article+actor,
# contains a head word, and has no first-person pronoun (which would signal
# actual speech: "la Camera mi permetta che richiami ...").
_ARTICLES = {"i", "gli", "le", "la", "l", "il", "molti", "moltissimi",
             "alcuni", "parecchi", "tutti", "tutta", "vari"}
_ACTORS = {"senatori", "deputati", "assemblea", "camera", "gallerie",
           "galleria", "pubblico", "ministri", "oratore", "presidente",
           "tribuna", "tribune", "onorevoli", "aula", "emiciclo"}
_FIRST_PERSON = {"io", "mi", "mio", "mia", "miei", "mie", "noi", "nostro",
                 "nostra", "nostri", "vi", "voi"}

# Editorial formulas extracted as a whole (matched against the full inner
# text, case-insensitive). Target: ("note", None) or a specific element.
FORMULAS = [
    # stenographer's annotation on written-answer requests (~15k occurrences)
    (re.compile(r"^(?:l['’]\s*|gl['’]\s*|gli\s+)?interrogant[ei]\s+chied(?:e|ono)"
                r"\s+la\s+risposta\s+scritta[.!]?$", re.I),
     ("note", None)),
    # the speaker reads (a document, the oath formula, ...)
    (re.compile(r"^legge(?:\s+la\s+form[uo]la(?:\s+del\s+giuramento)?)?[.!]?$", re.I),
     ("note", None)),
    (re.compile(r"^rilegge[.!]?$", re.I), ("note", None)),
    # manner-of-speech directions
    (re.compile(r"^interrompendo[.!]?$", re.I), ("note", None)),
    (re.compile(r"^con\s+(?:forza|calore|vivacità|energia|impeto)[.!]?$", re.I),
     ("note", None)),
    # roll-call annotation
    (re.compile(r"^non\s+è\s+presente[.!]?$", re.I), ("note", None)),
]

# ---------------------------------------------------------------------------
# Recognition
# ---------------------------------------------------------------------------

PAREN_RE = re.compile(r"\(([^()]*)\)")
_PART_SPLIT = re.compile(r"\s+[—–]\s+|\s+-\s+|;\s+")
_PUNCT_STRIP = re.compile(r"^[\s.,;:!«»\"“”*]+|[\s.,;:«»\"“”*]+$")


def _tokens(part):
    part = part.replace("’", "'").replace("*", " ")
    part = re.sub(r"\s+!", "!", part)          # "Bravo !" -> "Bravo!"
    out = []
    for w in part.split():
        w = w.lower()
        w = _PUNCT_STRIP.sub("", w)
        if not w or w == "!":
            continue
        # split leading elided article: all'estrema -> all + estrema
        if "'" in w:
            for piece in w.split("'"):
                if piece:
                    out.append(piece)
        else:
            out.append(w)
    return out


def classify(inner):
    """Classify the inner text of a parenthetical.

    Returns (element, type_) when it is a recognizable stage direction /
    editorial formula, else None. A single-part parenthetical qualifies only
    if every word is stage-direction vocabulary. A multi-part one
    ("X — Applausi — Y") qualifies as soon as one part is a pure stage
    phrase: dash-separated sequences containing one are stage directions
    throughout ("I senatori si rizzano — Applausi fragorosi"). When classes
    mix, the highest-priority one wins; the desc keeps the full text.
    """
    inner = " ".join(inner.replace("*", " ").split())
    if not inner:
        return None
    for rx, target in FORMULAS:
        if rx.match(inner.replace("’", "'")):
            return target
    parts = [p for p in _PART_SPLIT.split(inner) if _tokens(p)]
    found = []
    for part in parts:
        toks = _tokens(part)
        if "segni" in toks or "segno" in toks:
            # "Segni di approvazione/diniego/...": the gesture head governs
            part_heads = [("kinesic", "gesture")]
        else:
            part_heads = [HEADS[t] for t in toks if t in HEADS]
        pure = all(t in HEADS or t in SUPPORT for t in toks)
        # A part *opening* with a nominal head ("Interruzione del deputato X",
        # "Accenna al banco dei ministri") is a stage direction even when the
        # rest is open vocabulary (names, roles). Exclamation heads don't get
        # this shortcut: "(oh! sublime ideale!)" is rhetorical speech.
        head_first = bool(toks) and toks[0] in HEADS and not toks[0].endswith("!")
        actor_start = (len(toks) >= 3 and toks[0] in _ARTICLES
                       and any(t in _ACTORS for t in toks[:3])
                       and not any(t in _FIRST_PERSON for t in toks))
        if part_heads and (pure or head_first or actor_start):
            found.extend(part_heads)
        elif len(parts) == 1:
            return None
    if not found:
        return None
    for cand in _PRIORITY:
        if cand in found:
            return cand
    return found[0]


_WRAPPED = re.compile(r"^\(([^()]*)\)[.]?$")


def classify_note(content):
    """Classify a whole block-level note as a stage direction / formula.

    Stenographic stage directions at block level are printed fully wrapped in
    parentheses -- "(Si ride)", "(Commenti — Interruzioni)." -- so only such
    content is considered; free narrative ("Approvazione del disegno di
    legge...") never is. Returns (element, type_, desc) with element in
    {"vocal", "kinesic", "incident", "note"}, or None to leave the note as-is.
    """
    c = " ".join((content or "").replace("*", " ").split())
    m = _WRAPPED.match(c)
    if not m:
        return None
    target = classify(m.group(1))
    if target is None:
        return None
    element, type_ = target
    return element, type_, " ".join(m.group(1).split())


def extract(text):
    """Split running speech text into text and stage-direction parts.

    See module docstring for the part shapes. Unrecognized parentheticals
    stay embedded in the surrounding text part.
    """
    parts = []
    pos = 0
    pending = ""  # text accumulated since the last emitted stage part
    for m in PAREN_RE.finditer(text):
        inner = m.group(1)
        target = classify(inner)
        if target is None:
            continue
        pending += text[pos:m.start()]
        chunk = pending.strip()
        if chunk:
            parts.append(("text", chunk))
        pending = ""
        pos = m.end()
        element, type_ = target
        desc = " ".join(inner.replace("*", " ").split()).strip()
        parts.append(("stage", element, type_, desc, m.group(0)))
    pending += text[pos:]
    chunk = pending.strip()
    if chunk:
        parts.append(("text", chunk))
    if not parts:
        parts.append(("text", text.strip()))
    return parts


# ---------------------------------------------------------------------------
# CLI: rewrite speeches-json in place, splitting utterance blocks
# ---------------------------------------------------------------------------

def is_utterance_block(block):
    """Mirror of the utterance test in component.convert_component."""
    if block.get("type") != "text":
        return False
    label = block.get("speaker") or ""
    uris = [u for u in (block.get("speaker_uri") or []) if u and u != "none"]
    return bool(uris) or label not in ("", "none")


def split_block(block):
    """Split one utterance text block, extracted parentheticals becoming
    plain note blocks (same shape as pre-existing notes; the TEI conversion
    re-classifies them into vocal/kinesic/incident/note via classify_note).

    Returns the original block unchanged (in a 1-list) when there is nothing
    to extract, else the replacement block sequence.
    """
    content = block.get("content") or ""
    parts = extract(content)
    if len(parts) == 1 and parts[0][0] == "text":
        return [block]
    out = []
    for part in parts:
        if part[0] == "text":
            nb = dict(block)
            nb["content"] = part[1]
            out.append(nb)
        else:
            raw = part[4]
            out.append({
                "speaker": "none",
                "type": "note",
                "content": raw,
                "page_number_in_pdf": block.get("page_number_in_pdf"),
                "speaker_uri": ["none"],
            })
    return out


def migrate_stage_block(block):
    """Turn a legacy type="stage-direction" block back into a plain note."""
    return {
        "speaker": "none",
        "type": "note",
        "content": block.get("content") or "",
        "page_number_in_pdf": block.get("page_number_in_pdf"),
        "speaker_uri": ["none"],
    }


def process_file(path, apply=False):
    """Process one sitting JSON. Returns (n_extracted, per-target Counter)."""
    import json
    from collections import Counter

    with open(path, encoding="utf-8") as fh:
        blocks = json.load(fh)
    stats = Counter()
    out = []
    changed = False
    for b in blocks:
        if b.get("type") == "stage-direction":   # legacy format, normalize
            out.append(migrate_stage_block(b))
            stats["migrated"] += 1
            changed = True
            continue
        if not is_utterance_block(b):
            out.append(b)
            continue
        repl = split_block(b)
        if len(repl) > 1 or repl[0] is not b:
            changed = True
            stats["extracted"] += sum(1 for nb in repl if nb.get("type") == "note")
        out.extend(repl)
    if apply and changed:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=4)
    return stats["extracted"] + stats["migrated"], stats


def main(argv=None):
    import argparse
    import glob
    import os
    from collections import Counter

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)

    ap = argparse.ArgumentParser(
        prog="python -m convert.nonspeech",
        description="Extract stage-direction parentheticals from speeches-json "
                    "utterance blocks into stage-direction blocks. Dry-run by "
                    "default; pass --apply to rewrite the files in place.")
    ap.add_argument("files", nargs="*",
                    help="specific JSON files (default: all of --json-dir)")
    ap.add_argument("--json-dir", default=os.path.join(root, "speeches-json"))
    ap.add_argument("--apply", action="store_true",
                    help="rewrite the JSON files in place")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)

    files = args.files or sorted(glob.glob(os.path.join(args.json_dir, "*.json")))
    if args.limit:
        files = files[:args.limit]

    total = 0
    by_target = Counter()
    n_files_changed = 0
    for i, path in enumerate(files):
        n, stats = process_file(path, apply=args.apply)
        if n:
            n_files_changed += 1
        total += n
        by_target.update(stats)
        if (i + 1) % 1000 == 0:
            print(f"  {i + 1}/{len(files)} files, {total} extracted so far")

    mode = "processed" if args.apply else "would process"
    print(f"[{'apply' if args.apply else 'dry-run'}] {mode} {total} "
          f"non-speech notes in {n_files_changed}/{len(files)} files")
    for key, n in by_target.most_common():
        print(f"  {key:10} {n}")


if __name__ == "__main__":
    main()
