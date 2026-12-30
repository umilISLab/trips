"""Orchestrate the full JSON -> ParlaMint-IT-CD TEI conversion.

Usage:
    python -m convert [options]

    --json-dir   speeches-json
    --csv        convocations_merged.csv
    --wikidata   wikidata_matches.json
    --out        ParlaMint-IT-CD.TEI
    --limit N    only convert the first N (sorted) files (for sampling)
    --files ...  convert only these specific JSON basenames
    --no-wikidata  skip SPARQL enrichment (persons get minimal metadata)
    --page-breaks  emit <pb/> milestones for PDF page changes
    --republic   convert the Republic (1948-2026) straight from the SemParlIT
                 zips (--zips) into ParlaMint-IT-CD.TEI-rep/ instead
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
from collections import Counter, defaultdict

from .common import CORPUS_PREFIX, TEI_NS, subcorpus_id
from .metadata import (load_convocations, load_wikidata_matches, resolve_sitting,
                       resolve_republic, read_blocks, source_stem, zip_sources,
                       ZIP_SCHEME, FASCI_SITTING)
from .wikidata import enrich
from .camera import fetch_names, fetch_mandates, fetch_register, register_path
from . import supplement
from .orgs import build_list_org, term_period
from .persons import build_list_person
from .component import (convert_component, write_component, set_scope,
                        SCOPE_REPUBLIC, SCOPE_ALL)
from .respeaker import CORRECTIONS, load_corrections, apply_corrections
from .corpus import build_corpus, TAXONOMIES
from .taxonomy import build_assembly_taxonomy

# Taxonomies copied verbatim from upstream (the subcorpus one is generated instead).
# Everything except our own assembly taxonomy is copied verbatim from
# upstream -- including ParlaMint-taxonomy-subcorpus.xml, which 4.2.4
# reserves as a ParlaMint-wide file and which we no longer redefine.
COPIED_TAXONOMIES = [t for t in TAXONOMIES if "assembly" not in t]

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UPSTREAM_TAX = os.path.join(ROOT, "ParlaMint-upstream", "Samples", "ParlaMint-IT")


def gather(files, convocations, wd_matches, corrections=None, republic=False):
    """First pass: resolve sittings, build the speaker/party universe and term bounds.

    `corrections` (PLAN 1.2 C) is applied here as well as in pass 2 so that the
    person universe behind listPerson is the corrected one -- otherwise a
    persona that only ever appears through a misattribution would still be
    declared, and the one it is corrected to might be missing its term.
    """
    speakers: dict[str, dict] = {}
    term_bounds: dict[str, list] = defaultdict(list)
    resolved = []          # (path, stem, sitting)
    unresolved = []
    corrupt = []           # files that fail to parse as JSON

    for path in files:
        stem = source_stem(path)
        # with --all the source decides: the Republic is read from the zips
        rep = republic or path.startswith(ZIP_SCHEME)
        if not rep:
            sitting = resolve_sitting(stem, convocations)
            if sitting is None:
                unresolved.append(stem)
                continue
        # Parse the JSON first; a corrupt/truncated file is skipped, not fatal.
        try:
            blocks = read_blocks(path)
        except (ValueError, OSError) as exc:
            corrupt.append((stem, str(exc)[:80]))
            continue
        if rep:
            # The Republican sitting needs the blocks: the HTML-derived ones
            # carry their own source URLs.
            sitting = resolve_republic(stem, convocations, blocks)
            if sitting is None:
                unresolved.append(stem)
                continue
        resolved.append((path, stem, sitting))
        term_bounds[sitting.legislatura_uri].append(sitting.date)
        apply_corrections(blocks, int(sitting.date[:4]), corrections or {})

        for b in blocks:
            label = b.get("speaker") or ""
            for uri in b.get("speaker_uri") or []:
                if not uri or uri == "none":
                    continue
                rec = speakers.setdefault(uri, {"label": label, "qid": None,
                                                "terms": set()})
                if (not rec["label"] or rec["label"] in ("none", "unknown")) and label:
                    rec["label"] = label
                rec["terms"].add(sitting.legislatura_uri)
                wm = wd_matches.get(uri)
                if wm:
                    # Only the QID: the party lists `wikidata_matches.json` also
                    # carries are not encoded (PLAN 2.2 b).
                    rec["qid"] = wm.wikidata_qid

    bounds = {leg: (min(ds), max(ds)) for leg, ds in term_bounds.items() if ds}
    return speakers, bounds, resolved, unresolved, corrupt


def component_naming(resolved):
    """Assign each sitting its component xml:id/filename, disambiguating same-date sittings."""
    by_date: dict[str, list] = defaultdict(list)
    for path, stem, sitting in resolved:
        by_date[sitting.date].append((path, stem, sitting))
    naming = {}
    for date, items in by_date.items():
        # By the file's date, then by seduta id: the order of the first conversions, which
        # sorted file names of the form {date}_{seduta}_00 (1848-1948) and
        # {seduta}_00-{date} (Republic, where the two dates coincide), so that renaming the
        # JSON files does not renumber the components; '_' stands for the '_00' that
        # followed the id.
        items.sort(key=lambda t: (t[1].rsplit("-", 1)[-1], t[2].seduta_id + "_"))
        multi = len(items) > 1
        for i, (path, stem, sitting) in enumerate(items, 1):
            iso = f"{date[0:4]}-{date[4:6]}-{date[6:8]}"
            cid = f"{CORPUS_PREFIX}_{iso}"
            if multi:
                cid = f"{cid}-{i}"
            naming[stem] = cid
    return naming


def sitting_number(sitting):
    """Human sitting number from the source URL (sedNNN) or the seduta id digits.

    Leading zeros are stripped in both branches, so the Consulta's 'sed008' and
    the Kingdom's 'sed009' both read 'Seduta 8'/'Seduta 9'."""
    import re
    if getattr(sitting, "number", ""):
        return sitting.number
    m = re.search(r"sed0*(\d+)", sitting.url or "")
    if not m:
        m = re.search(r"(\d+)$", sitting.seduta_id)
    return str(int(m.group(1))) if m else sitting.seduta_id


def main(argv=None):
    ap = argparse.ArgumentParser(prog="convert")
    ap.add_argument("--json-dir", nargs="+",
                    default=[os.path.join(ROOT, "speeches-json")],
                    help="one or more directories of per-sitting JSON files")
    ap.add_argument("--csv", default=os.path.join(ROOT, "convocations_merged.csv"))
    ap.add_argument("--wikidata", default=os.path.join(ROOT, "wikidata_matches.json"))
    ap.add_argument("--out", default=None,
                    help=f"output dir (default {CORPUS_PREFIX}.TEI, or "
                         f"{CORPUS_PREFIX}.TEI-rep with --republic)")
    ap.add_argument("--republic", action="store_true",
                    help="convert the Republican sittings (1948-2026) read "
                         "directly from the SemParlIT zips")
    ap.add_argument("--all", action="store_true",
                    help="the whole corpus, 1848-2026, in one run: speeches-json "
                         "(--json-dir) and the SemParlIT zips (--zips)")
    ap.add_argument("--zips", nargs="+",
                    default=[os.path.join(ROOT, "SemParlIT_leg01-12.zip"),
                             os.path.join(ROOT, "SemParlIT_leg13-19.zip")],
                    help="SemParlIT zips read by --republic")
    ap.add_argument("--cache", default=os.path.join(ROOT, "wikidata_persons.cache.json"))
    ap.add_argument("--camera-cache",
                    default=os.path.join(ROOT, "camera_persons.cache.json"))
    ap.add_argument("--no-camera", action="store_true",
                    help="skip dati.camera canonical-name enrichment (no network)")
    ap.add_argument("--cached-camera-names", action="store_true",
                    help="use only the names already in --camera-cache (no "
                         "SPARQL), e.g. while the dati.camera endpoint is "
                         "down; the cached office register is still used")
    ap.add_argument("--corrections", default=CORRECTIONS,
                    help="speaker-attribution corrections built by "
                         "`python -m convert.respeaker` (PLAN 1.2 C)")
    ap.add_argument("--no-corrections", action="store_true",
                    help="convert the raw JSON attributions unchanged")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--files", nargs="*", default=None)
    ap.add_argument("--no-wikidata", action="store_true")
    ap.add_argument("--page-breaks", action="store_true")
    ap.add_argument("--metadata-only", action="store_true",
                    help="regenerate listPerson/listOrg/taxonomies only; "
                         "skip component files and the corpus root")
    args = ap.parse_args(argv)
    if args.out is None:
        args.out = os.path.join(
            ROOT, f"{CORPUS_PREFIX}.TEI" + ("-rep" if args.republic else
                                            "-all" if args.all else ""))
    if args.republic:
        set_scope(SCOPE_REPUBLIC)
    if args.all:
        set_scope(SCOPE_ALL)

    print("[load] convocations + wikidata matches...")
    convocations = load_convocations(args.csv)
    wd_matches = load_wikidata_matches(args.wikidata)

    dirs = args.json_dir if isinstance(args.json_dir, list) else [args.json_dir]
    if args.republic:
        files = sorted(zip_sources(args.zips), key=source_stem)
        if args.files:
            want = {f[:-5] if f.endswith(".json") else f for f in args.files}
            files = [f for f in files if source_stem(f) in want]
        elif args.limit:
            files = files[:args.limit]
        dirs = args.zips
    elif args.files:
        files = []
        for f in args.files:
            name = f if f.endswith(".json") else f + ".json"
            for d in dirs:
                cand = os.path.join(d, name)
                if os.path.exists(cand):
                    files.append(cand)
                    break
        if args.all:
            want = {f[:-5] if f.endswith(".json") else f for f in args.files}
            files += [z for z in zip_sources(args.zips) if source_stem(z) in want]
            dirs = dirs + args.zips
    else:
        files = []
        for d in dirs:
            files += glob.glob(os.path.join(d, "*.json"))
        files = sorted(files)
        if args.all:
            files += sorted(zip_sources(args.zips), key=source_stem)
            dirs = dirs + args.zips
        if args.limit:
            files = files[:args.limit]
    # guard against duplicate basenames across dirs (last would overwrite components)
    seen: dict[str, str] = {}
    for p in files:
        b = source_stem(p)
        if b in seen:
            print(f"  [warn] duplicate basename across dirs: {b} "
                  f"({seen[b]} vs {p}); keeping first")
        else:
            seen[b] = p
    files = list(seen.values())
    print(f"[load] {len(files)} JSON files to convert from {len(dirs)} dir(s)")

    corrections = {} if args.no_corrections else load_corrections(args.corrections)
    print(f"[load] {len(corrections)} speaker-attribution corrections")

    print("[pass 1] gathering speakers and term bounds...")
    speakers, term_bounds, resolved, unresolved, corrupt = gather(
        files, convocations, wd_matches, corrections, republic=args.republic)
    print(f"  speakers={len(speakers)} "
          f"terms={len(term_bounds)} resolved={len(resolved)} "
          f"unresolved={len(unresolved)} corrupt={len(corrupt)}")
    if corrupt:
        with open(os.path.join(ROOT, "corrupt_json.log"), "w", encoding="utf-8") as fh:
            for stem, err in corrupt:
                fh.write(f"{stem}\t{err}\n")
        print(f"  [warn] {len(corrupt)} unparseable JSON files skipped "
              f"(written to corrupt_json.log)")

    # Wikidata enrichment
    if args.no_wikidata:
        enriched = {}
    else:
        qids = {r["qid"] for r in speakers.values() if r.get("qid")}
        enriched = enrich(qids, args.cache)

    # dati.camera canonical names (registry cognome/nome for the person URIs)
    # plus the office register: the mandate periods the @who audit checks
    # attributions against, and the dated affiliations of PLAN 2.2 a.
    mandates_cache = os.path.join(ROOT, "camera_mandates.cache.json")
    if args.no_camera:
        camera_names, register = {}, None
    else:
        if args.cached_camera_names:
            with open(args.camera_cache, encoding="utf-8") as fh:
                camera_names = json.load(fh)
            missing = len(set(speakers) - set(camera_names))
            print(f"[camera] names from cache only; {missing} personas uncached")
        else:
            camera_names = fetch_names(set(speakers), args.camera_cache)
        fetch_mandates(set(speakers), mandates_cache)
        register = fetch_register(register_path(mandates_cache))
        # what the cached register lacks (open-ended records, names), from
        # Wikidata and the reports; never overrides it (convert/supplement.py)
        supplement.apply(register, camera_names, supplement.load())

    # Terms run from constitution to dissolution, not from our first sitting to
    # our last; the mandates are dated against the former.
    official_terms = (register or {}).get("terms", {})
    term_periods = {uri: term_period(uri, bounds, official_terms)
                    for uri, bounds in term_bounds.items()}

    # Cabinets that overlap the corpus. Everything the register knows past the
    # last sitting belongs to a later corpus, not this one.
    governments = {}
    if register and term_periods:
        lo = min(f for f, _t in term_periods.values())
        hi = max(t for _f, t in term_periods.values())
        governments = {uri: rec for uri, rec in register["governments"].items()
                       if rec["from"] <= hi and rec["to"] >= lo}
        print(f"[load] register: {len(governments)} cabinets overlap "
              f"{lo}..{hi}")

    os.makedirs(args.out, exist_ok=True)

    # metadata files
    print("[write] listOrg + listPerson...")
    build_list_org(term_periods,
                   os.path.join(args.out, f"{CORPUS_PREFIX}-listOrg.xml"),
                   governments=governments)
    build_list_person(speakers, enriched,
                      os.path.join(args.out, f"{CORPUS_PREFIX}-listPerson.xml"),
                      camera_names=camera_names, register=register,
                      declared_terms=term_periods,
                      declared_governments={u: (r["from"], r["to"])
                                            for u, r in governments.items()})

    # subcorpus (political-era) taxonomy, generated from the eras actually present
    sub_bounds: dict[str, list] = defaultdict(list)
    for leg_uri, (lo, hi) in term_bounds.items():
        sub_bounds[subcorpus_id(leg_uri)].extend([lo, hi])
    subcorpus_bounds = {s: (min(ds), max(ds)) for s, ds in sub_bounds.items()}
    build_assembly_taxonomy(subcorpus_bounds,
                            os.path.join(args.out,
                                         "ParlaMint-IT-CD-taxonomy-assembly.xml"))

    # copy the remaining taxonomies verbatim from upstream
    for tax in COPIED_TAXONOMIES:
        src = os.path.join(UPSTREAM_TAX, tax)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(args.out, tax))
        else:
            print(f"  [warn] taxonomy missing in upstream: {tax}")

    if args.metadata_only:
        print("[done] metadata regenerated (components and root left untouched)")
        if unresolved:
            print(f"[note] {len(unresolved)} files unresolved")
        return

    # components
    naming = component_naming(resolved)
    tag_counts: Counter = Counter()
    totals = {"speeches": 0, "words": 0}
    components = []   # (relative href, legislatura_uri)

    print(f"[pass 2] converting {len(resolved)} components...")
    file_rows = []
    for i, (path, stem, sitting) in enumerate(sorted(resolved, key=lambda t: t[1])):
        cid = naming[stem]
        file_rows.append(_file_row(path, stem, sitting, f"{sitting.date[0:4]}/{cid}.xml"))
        year = sitting.date[0:4]
        sno = sitting_number(sitting)
        tei, nsp, nw = convert_component(path, sitting, sno, cid,
                                         page_breaks=args.page_breaks,
                                         corrections=corrections)
        year_dir = os.path.join(args.out, year)
        os.makedirs(year_dir, exist_ok=True)
        out_file = os.path.join(year_dir, f"{cid}.xml")
        write_component(tei, out_file)
        components.append((f"{year}/{cid}.xml", sitting.legislatura_uri))
        totals["speeches"] += nsp
        totals["words"] += nw
        _count_tags(tei, tag_counts)
        if (i + 1) % 500 == 0:
            print(f"  {i+1}/{len(resolved)}")

    write_files_tsv(file_rows, os.path.join(args.out, f"{CORPUS_PREFIX}-files.tsv"))

    # corpus root
    print("[write] teiCorpus root...")
    components.sort(key=lambda c: c[0])
    build_corpus(term_bounds, components, totals, dict(tag_counts),
                 os.path.join(args.out, f"{CORPUS_PREFIX}.xml"),
                 sitting_dates=[s.date for _p, _st, s in resolved])

    print(f"[done] {len(components)} components, "
          f"{totals['speeches']} speeches, {totals['words']} words -> {args.out}")
    if unresolved:
        print(f"[note] {len(unresolved)} files unresolved (no metadata): "
              f"{unresolved[:5]}{'...' if len(unresolved) > 5 else ''}")


# The deposited JSON archives, by the folder their members sit in.
DEPOSIT_JSON = {"speeches-json": "data-1848-1948-json.zip",
                "SemParlIT_leg01-12": "data-1948-1996-json.zip",
                "SemParlIT_leg13-19": "data-1996-2026-json.zip"}


def _file_row(path, stem, sitting, tei_file):
    """One row of ParlaMint-IT-CD-files.tsv: where the JSON of a sitting is in
    the deposit, its TEI component, and the sitting's metadata."""
    if path.startswith(ZIP_SCHEME):
        member = path.rsplit("!", 1)[-1]
    else:
        member = f"{os.path.basename(os.path.dirname(path))}/{os.path.basename(path)}"
    folder = member.split("/", 1)[0]
    # The Camera dei Fasci documents have no sitting of their own in
    # dati.camera.it, which files them all under sr30001.
    uri = FASCI_SITTING if sitting.seduta_id.startswith("DC") else sitting.seduta_uri
    leg = sitting.legislatura_uri.rsplit("/", 1)[-1]
    d = sitting.date
    return [DEPOSIT_JSON.get(folder, folder), member, tei_file, uri,
            f"{d[0:4]}-{d[4:6]}-{d[6:8]}", leg, sitting.url]


def write_files_tsv(rows, out_path):
    import csv
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["json_archive", "json_file", "tei_file", "sitting_uri", "date",
                    "legislature", "source_url"])
        w.writerows(sorted(rows, key=lambda r: (r[4], r[2])))
    print(f"[write] {os.path.basename(out_path)}: {len(rows)} sittings")


def _count_tags(tei, counter):
    """Accumulate the root tagsDecl.

    Guidelines 4.2.3: tagUsage counts the tags of the data part, *not* of the
    TEI header -- so this walks <text>, exactly like upstream's
    parlamint-add-common-content.xsl (`tei:TEI/tei:text/descendant-or-self::*`).
    """
    from lxml import etree
    text = tei.find(f"{{{TEI_NS}}}text")
    if text is None:
        return
    for el in text.iter():
        if isinstance(el.tag, str):
            counter[etree.QName(el).localname] += 1


if __name__ == "__main__":
    main()
