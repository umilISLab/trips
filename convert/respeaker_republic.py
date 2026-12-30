"""Repair speaker attributions in the Republic (1948-2026), Q8 of the revision.

`internal-validation/revision/republic_attribution_audit.py` flags every
label-persona pair of the SemParlIT zips whose sittings fall outside all the
persona's mandates and offices and/or whose printed label names someone else.
This module turns the flagged pairs into corrections, with the rule of
`convert.respeaker` (PLAN 1.2 C): a block is re-linked to the persona whose
surname the label prints verbatim when exactly one such persona held a mandate
or office in that year.

Which pairs are corrected:
  auto    both signals (outside AND label mismatch): re-linked if the rule finds
          the printed person, otherwise unlinked (`["none"]`) -- the label does
          not name the assigned persona and the date excludes them;
  review  label mismatch only, >= REVIEW_MIN blocks: proposals written to
          internal-validation/republic-respeaker-review.tsv, decided by hand in
          REVIEW_DECISIONS below (accept the proposal, unlink, or keep);
  smaller mismatch-only pairs are left as they are (mostly spelling variants).

The names come from dati.camera.it (`camera_persons.cache.json`) and, for the
persons it lacks, from Wikidata (`wikidata_persons.cache.json`) and the
supplement (`register_supplement.json`); the years of office from
`camera_mandates.cache.json` plus the supplement.

    python -m convert.respeaker_republic              # proposals + changelog dry run
    python -m convert.respeaker_republic --apply      # merge into speaker_uri_corrections.json
    python -m convert.respeaker_republic --write-zips # rewrite the zips (backup first)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import zipfile
from collections import Counter, defaultdict

from .respeaker import (CORRECTIONS, Registry, apply_corrections, classify, key,
                        load_corrections, load_entries, norm, person_id)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIT = os.path.join(ROOT, "internal-validation", "revision", "republic_attribution_audit.tsv")
REVIEW = os.path.join(ROOT, "internal-validation", "republic-respeaker-review.tsv")
ZIPS = [os.path.join(ROOT, "SemParlIT_leg01-12.zip"), os.path.join(ROOT, "SemParlIT_leg13-19.zip")]
PERSONA = "http://dati.camera.it/ocd/persona.rdf/"
STEM = re.compile(r"/s(\d{2})\d{4}-(\d{8})\.json$")
REVIEW_MIN = 50
SOURCE = "republic-audit-2026-12"

# Decisions on the review set, by (persona id, label): "accept" takes the
# proposed persona, "none" unlinks, "keep" leaves the attribution. Filled after
# reading republic-respeaker-review.tsv; pairs not listed are kept.
# A persona id ("p24070") links to that persona: the printed person, found by
# hand where the rule finds no unique candidate. Decided on 18 Dec 2026 from
# republic-respeaker-review.tsv; the reasons are in DATA-TODO.md (Q8).
_NATALI = "NATALI, MINISTRO DELL'AGRICOLTURA E DELLE FORESTE"
REVIEW_DECISIONS: dict[tuple[str, str], str] = {
    # the rule's proposal is the printed person
    ("p9570", _NATALI): "accept", ("p320", _NATALI): "accept",
    ("p9570", "NATALI, MINISTRO DELLA MARINA MERCANTILE"): "accept",
    ("p9570", "NATALI, MINISTRO DEI LAVORI PUBBLICI"): "accept",
    ("p9570", "NATALI, SOTTOSEGRETARIO DI STATO PER LE FINANZE"): "accept",
    ("p6150", "VINCENZO VITI"): "accept",
    ("p16690", "SENESE, SOTTOSEGRETARIO DI STATO ALLA PRESIDENZA DEL CONSIGLIO DEI MINISTRI"): "accept",
    ("p16690", "SENESE, SOTTOSEGRETERIO DI STATO ALLA PRESIDENZA DEL CONSIGLIO DEI MINISTRI"): "accept",
    ("p7040", "CORBELLINI"): "accept",
    ("p27000", "BIANCO SIGNOR PRESIDENTE"): "accept",
    # the printed person, looked up in the register (in office on the dates)
    ("p23640", "GIOVANNI NEGRI"): "p24070",
    ("p29070", "BRUNO ZEVI"): "p30840",
    ("p35160", "FRANCO BARBERI, SOTTOSEGRETARIO DI STATO ALLA PRESIDENZA DEL CONSIGLIO DEI MINISTRI"): "p300015",
    ("p35160", "FRANCO BARBERI, SOTTOSEGRETERIO DI STATO ALLA PRESIDENZA DEL CONSIGLIO DEI MINISTRI"): "p300015",
    ("p33220", "GIANNI LETTA, SOTTOSEGRETARIO DI STATO ALLA PRESIDENZA DEL CONSIGLIO DEI MINISTRI"): "p300126",
    # a presidency line taken for the speaker: the vice-president it names
    ("p4610", "PRESIDENZA DEL VICEPRESIDENTE LUCIFREDI"): "p3510",
    ("p18950", "PRESIDENZA DEL VICEPRESIDENTE MARTINO"): "p13430",
    ("p200511", "PRESIDENZA DEL VICEPRESIDENTE D'ONOFRIO"): "p11390",
    ("p2630", "PRESIDENZA DEL VICEPRESIDENTE MARTINI"): "p3820",
    ("p60694", "PRESIDENZA DEL PRESIDENTE LEONILDE IOTTI"): "p3140",
    # not a person, or a person not in office and not in the register: unlinked
    ("p15760", "LA CAMERA"): "none", ("p29100", "LA CAMERA"): "none", ("p11710", "LA CAMERA"): "none",
    ("p4190", "PROFESSOR MONOD"): "none", ("p25630", "CONTRODEUCETE"): "none",
    ("p12080", "CASONI"): "none", ("p9050", "SENATORE MENGHI"): "none",
    ("p200467", "VINCIUGUERRA"): "none", ("p16330", "TARTAGLIONE"): "none",
    ("p26890", "CANNONE"): "none", ("p16930", "SENATORI BRANCA ED ALTRI"): "none",
    # every other review pair is kept: spelling variants (GOEHRING, JERVOLINO,
    # PALLENZONA ...) or the same person under another name (Carla Mazzuca
    # Poggiolini, Natalia Ginzburg, Gina Lagorio = Luigina Bernocco Garzanti,
    # Claudio Borghi Aquilini, Rodolfo Tambroni Armaroli, Letizia Moratti)
}


def registry() -> Registry:
    with open(os.path.join(ROOT, "camera_persons.cache.json"), encoding="utf-8") as fh:
        persons = {u: dict(r) for u, r in json.load(fh).items() if r}
    with open(os.path.join(ROOT, "wikidata_persons.cache.json"), encoding="utf-8") as fh:
        wd = json.load(fh)
    with open(os.path.join(ROOT, "wikidata_matches.json"), encoding="utf-8") as fh:
        for r in json.load(fh):
            q = (r.get("wikidata_uri") or "").rsplit("/", 1)[-1]
            e = wd.get(q) or {}
            p = persons.setdefault(r["camera_uri"], {})
            if not p.get("cognome") and e.get("surname"):
                p["cognome"], p["nome"] = e["surname"], e.get("forename")
    sup = {}
    sp = os.path.join(ROOT, "register_supplement.json")
    if os.path.exists(sp):
        with open(sp, encoding="utf-8") as fh:
            sup = json.load(fh)
    for u, n in sup.get("names", {}).items():
        p = persons.setdefault(u, {})
        if not p.get("cognome") and n.get("surname"):
            p["cognome"], p["nome"] = n["surname"], n.get("forename")
    with open(os.path.join(ROOT, "camera_mandates.cache.json"), encoding="utf-8") as fh:
        mandates = {u: [tuple(x) for x in v] for u, v in json.load(fh).items()}
    for part in ("mandates", "government"):
        for u, recs in sup.get(part, {}).items():
            for r in recs:
                to = r["to"] if r["to"] != "99991231" else "20261231"
                mandates.setdefault(u, []).append((int(r["from"][:4]), int(to[:4])))
    return Registry(persons, mandates)


def selected_pairs():
    auto, review = set(), set()
    with open(AUDIT, encoding="utf-8") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            pair = (r["persona"], r["label"])
            if int(r["both"]) > 0:
                auto.add(pair)
            elif int(r["mismatch"]) > 0 and int(r["outside"]) == 0 and int(r["blocks"]) >= REVIEW_MIN:
                review.add(pair)
    return auto, review - auto


def scan(reg, auto, review):
    """Per correction key: blocks, the selection it came from and the verdict."""
    found = {}
    for zp in ZIPS:
        with zipfile.ZipFile(zp) as zf:
            for name in zf.namelist():
                m = STEM.search(name)
                if not m:
                    continue
                year = int(m.group(2)[:4])
                for b in json.loads(zf.read(name)):
                    uris = [u for u in (b.get("speaker_uri") or []) if u and u != "none"]
                    if len(uris) != 1:
                        continue
                    pid, label = person_id(uris[0]), (b.get("speaker") or "").strip()
                    which = "auto" if (pid, label) in auto else "review" if (pid, label) in review else None
                    if not which:
                        continue
                    k = key(label, pid, year)
                    if k not in found:
                        verdict, extra = classify(reg, label, uris[0], year)
                        found[k] = {"which": which, "pid": pid, "label": label, "year": year,
                                    "verdict": verdict, "cand": extra, "blocks": 0}
                    found[k]["blocks"] += 1
    return found


def full_name(reg, uri):
    return " ".join(x for x in (reg.surname.get(uri), reg.forename.get(uri)) if x)


def decide(reg, found):
    """Correction entries {key: {to, blocks, from_name, to_name, source}}."""
    out = {}
    for k, f in found.items():
        old = PERSONA + f["pid"]
        if f["which"] == "auto":
            to = f["cand"] if f["verdict"] == "fixed" else "none"
        else:
            d = REVIEW_DECISIONS.get((f["pid"], f["label"]), "keep")
            if d == "keep":
                continue
            to = (PERSONA + d if d.startswith("p") else
                  f["cand"] if d == "accept" and f["verdict"] == "fixed" else
                  "none" if d == "none" else None)
            if to is None:
                continue
        out[k] = {"to": to if to == "none" else str(to), "blocks": f["blocks"],
                  "from_name": full_name(reg, old),
                  "to_name": "" if to == "none" else full_name(reg, str(to)),
                  "source": SOURCE, "selection": f["which"]}
    return out


def write_review(reg, found):
    rows = defaultdict(lambda: Counter())
    meta = {}
    for f in found.values():
        if f["which"] != "review":
            continue
        pair = (f["pid"], f["label"])
        rows[pair][f["verdict"]] += f["blocks"]
        if f["verdict"] == "fixed":
            meta[pair] = person_id(str(f["cand"]))
        elif f["verdict"] == "ambiguous":
            meta.setdefault(pair, " ".join(person_id(c) for c in f["cand"]))
    with open(REVIEW, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["persona", "label", "persona_name", "blocks", "verdicts", "proposed", "proposed_name"])
        for pair, c in sorted(rows.items(), key=lambda kv: -sum(kv[1].values())):
            prop = meta.get(pair, "")
            pname = full_name(reg, PERSONA + prop) if prop and " " not in prop else ""
            w.writerow([pair[0], pair[1], full_name(reg, PERSONA + pair[0]), sum(c.values()),
                        ", ".join(f"{v} {n}" for v, n in c.most_common()), prop, pname])


def write_zips(table: dict[str, str], suffix: str):
    """Rewrite each zip with the corrections applied, after a dated backup.
    Members that need no correction are copied byte for byte."""
    for zp in ZIPS:
        backup = zp[:-4] + f"-backup-{suffix}.zip"
        if not os.path.exists(backup):
            shutil.copy2(zp, backup)
        tmp = zp + ".tmp"
        n_blocks = n_files = 0
        with zipfile.ZipFile(backup) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                data = src.read(info)
                m = STEM.search(info.filename)
                if m:
                    blocks = json.loads(data)
                    n = apply_corrections(blocks, int(m.group(2)[:4]), table)
                    if n:
                        data = json.dumps(blocks, ensure_ascii=False, indent=4).encode("utf-8")
                        n_blocks += n
                        n_files += 1
                dst.writestr(info, data)
        os.replace(tmp, zp)
        print(f"[zip] {os.path.basename(zp)}: {n_blocks} blocks in {n_files} files corrected "
              f"(backup {os.path.basename(backup)})")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m convert.respeaker_republic")
    ap.add_argument("--apply", action="store_true", help="merge into speaker_uri_corrections.json")
    ap.add_argument("--write-zips", action="store_true", help="rewrite the zips from the changelog")
    ap.add_argument("--backup-suffix", default="20261218")
    args = ap.parse_args(argv)

    if args.write_zips:
        write_zips(load_corrections(), args.backup_suffix)
        return

    reg = registry()
    auto, review = selected_pairs()
    found = scan(reg, auto, review)
    write_review(reg, found)
    entries = decide(reg, found)
    c = Counter((e["selection"], "unlink" if e["to"] == "none" else "relink") for e in entries.values())
    blocks = Counter()
    for e in entries.values():
        blocks[(e["selection"], "unlink" if e["to"] == "none" else "relink")] += e["blocks"]
    print(f"[respeaker-republic] auto pairs {len(auto)}, review pairs {len(review)}; "
          f"keys {len(found)}")
    for k in sorted(c):
        print(f"  {k[0]:6} {k[1]:6} {c[k]:4} keys {blocks[k]:6} blocks")
    print(f"  review proposals -> {REVIEW}")
    if args.apply:
        log = load_entries()
        log.update(entries)
        with open(CORRECTIONS, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["corrections"] = dict(sorted(log.items()))
        with open(CORRECTIONS, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1)
        print(f"  {len(entries)} entries merged into {os.path.basename(CORRECTIONS)} "
              f"({len(log)} in all)")


if __name__ == "__main__":
    main()
