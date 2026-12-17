"""
HTML pipeline for the Camera dei Deputati, Republic legislatures XIII-XIX.

From legislature XIII on, the stenographic reports are born-digital HTML, so no
OCR/VLM is needed. This script (CPU only) enumerates the sittings on
documenti.camera.it, caches the raw HTML, parses it into the per-sitting JSON
format of the PDF pipeline and links speakers to dati.camera.it persons.

    python html_main.py fetch  --legs 13-19   # enumerate + download (resumable, polite)
    python html_main.py parse  --legs 13-19   # cached HTML -> output/processed/*.json
    python html_main.py qa     --legs 13-19   # coverage and linking reports
    python html_main.py all    --legs 13-19   # fetch, parse, qa (the default)
    python html_main.py --check-missing       # final reports without a processed JSON

See src/html_fetch.py, src/html_parse.py, src/html_parse_legacy.py and
src/html_link.py for the details.
"""

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import sys
import traceback
from collections import Counter

import pandas as pd

from src.config import (
    CONVOCATIONS_FILE,
    HTML_LEGISLATURES,
    HTML_REFETCH_RECENT_DAYS,
    HTML_REPORTS_DIR,
    HTML_REQUEST_MIN_DELAY_SECONDS,
    OUTPUT_DIR,
)
from src.document_processor import DocumentProcessor
from src.html_fetch import (
    KnownSittings,
    PoliteSession,
    fetch_legislature,
    iter_metas,
    read_raw,
    report_base_url,
    sample_numbers,
    sitting_dir,
    write_manifest,
)
from src.html_link import link_items, load_or_build_roster, make_speaker_check
from src.html_parse import parse_family_a
from src.html_parse_legacy import parse_family_b
from src.sitting_names import republic_file_id
from src.utils import save_json

PROCESSED_DIR = os.path.join(OUTPUT_DIR, "processed")
PRIVATE_KEYS = ("_speaker",)

# Set in the parent before forking parse workers, so children inherit them.
_ROSTERS: dict = {}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def parse_legs(text: str) -> list[int]:
    legs = []
    for part in text.split(","):
        if "-" in part:
            a, b = part.split("-")
            legs.extend(range(int(a), int(b) + 1))
        elif part.strip():
            legs.append(int(part))
    bad = [l for l in legs if l not in HTML_LEGISLATURES]
    if bad:
        raise SystemExit(f"Legislatures {bad} are not handled by the HTML pipeline ({HTML_LEGISLATURES}).")
    return sorted(set(legs))


def parse_sittings(text: str | None) -> list[tuple[int, int]]:
    out = []
    for token in (text or "").split(","):
        m = re.fullmatch(r"\s*s(\d+)_(\d+)\s*", token)
        if m:
            out.append((int(m.group(1)), int(m.group(2))))
        elif token.strip():
            raise SystemExit(f"Bad sitting id {token!r} (expected e.g. s19_140)")
    return out


def processed_path(meta: dict) -> str:
    file_id = republic_file_id(meta["leg"], meta["num"])  # s{LL}{NNNN}, like the Kingdom's sr{LL}{NNN}
    name = DocumentProcessor.build_pdf_output_name(file_id, 0, meta["date"])
    return os.path.join(PROCESSED_DIR, f"{name}.json")


def raw_files(meta: dict) -> list[str]:
    return [n for n, f in meta.get("files", {}).items() if f.get("status") == 200]


def is_processable(meta: dict, include_drafts: bool) -> bool:
    if meta.get("date") is None:
        return False
    return meta.get("status") == "final" or (include_drafts and meta.get("status") == "draft")


def needs_parse(meta: dict, overwrite: bool) -> bool:
    out = processed_path(meta)
    if overwrite or not os.path.isfile(out) or os.path.getsize(out) == 0:
        return True
    folder = sitting_dir(meta["leg"], meta["num"])
    newest_raw = max((os.path.getmtime(os.path.join(folder, n)) for n in raw_files(meta)), default=0)
    return newest_raw > os.path.getmtime(out)


# --------------------------------------------------------------------------- #
# Stages
# --------------------------------------------------------------------------- #


def run_fetch(args, legs: list[int], known: KnownSittings) -> None:
    session = PoliteSession(min_delay=args.min_delay)
    targets = parse_sittings(args.sittings)
    started = dt.datetime.now()
    for leg in legs:
        if targets:
            numbers, probe = [n for l, n in targets if l == leg], False
            if not numbers:
                continue
        elif args.sample:
            numbers, probe = sample_numbers(leg, known, args.sample, args.seed), False
        else:
            numbers, probe = None, True
        print(f"\n=== Fetching legislature {leg} ===")
        stats = fetch_legislature(
            session, leg, known, numbers=numbers, probe=probe,
            refetch_days=args.refetch_days, force=args.refetch,
        )
        print(f"Legislature {leg}: {stats}")
    manifest = write_manifest(legs)
    elapsed = dt.datetime.now() - started
    print(f"\nFetch done: {session.n_requests} requests in {elapsed}. Manifest: {len(manifest)} sittings.")


def _parse_one(meta: dict, overwrite: bool) -> dict:
    """Parses, links and saves one sitting. Runs in a worker process."""
    row = {
        "seduta_id": meta["seduta_id"], "leg": meta["leg"], "num": meta["num"],
        "date": meta["date"], "family": meta["family"], "status": "ok",
    }
    try:
        leg, num = meta["leg"], meta["num"]
        if meta["family"] == "A":
            items, pinfo = parse_family_a(read_raw(leg, num, "stenografico.htm"), meta["url"])
            roster = _ROSTERS.get(leg)  # only used for the rare speech without idPersona
        else:
            roster = _ROSTERS.get(leg)
            files = {n: read_raw(leg, num, n) for n in raw_files(meta)}
            check = make_speaker_check(roster, meta["date"])
            items, pinfo = parse_family_b(files, meta["sections"], report_base_url(leg, num), check)
        lstats = link_items(items, meta["family"], meta["date"], roster)
        for item in items:
            for key in PRIVATE_KEYS:
                item.pop(key, None)

        out = processed_path(meta)
        save_json(items, out + ".part")
        os.replace(out + ".part", out)

        types = Counter(i["type"] for i in items)
        row.update(
            {
                "items": len(items),
                **{f"n_{t.replace('-', '_')}": types.get(t, 0) for t in ("text", "note", "section-header", "table")},
                "pages": max((i["page_number_in_pdf"] for i in items), default=0),
                "speech_items": lstats["speech_items"],
                "linked_items": lstats["linked_items"],
                "link_methods": json.dumps(lstats["methods"], ensure_ascii=False),
                "unresolved": json.dumps(lstats["unresolved"], ensure_ascii=False),
                "unknown_classes": json.dumps(pinfo.get("unknown_classes") or pinfo.get("unknown_anchors") or {}),
                "unlinked_interventions": pinfo.get("unlinked_interventions", 0),
                "chairs": json.dumps(pinfo.get("chairs_seen", []), ensure_ascii=False),
                "spres_chairs": json.dumps(pinfo.get("spres_chairs", []), ensure_ascii=False),
                "duplicate_sections": json.dumps(pinfo.get("duplicate_sections", [])),
                "placeholder_links": pinfo.get("placeholder_links", 0),
                "output": out,
            }
        )
    except Exception as e:  # keep going; the row records the failure
        row.update({"status": "error", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc(limit=3)})
    return row


def run_parse(args, legs: list[int]) -> pd.DataFrame:
    targets = set(parse_sittings(args.sittings))
    metas = [
        m for m in iter_metas(legs)
        if is_processable(m, args.include_drafts) and (not targets or (m["leg"], m["num"]) in targets)
    ]
    todo = [m for m in metas if needs_parse(m, args.overwrite)]
    print(f"\n{len(metas)} parsable sittings cached; {len(todo)} to (re)parse.")
    if not todo:
        return pd.DataFrame()

    # XIII-XIV need the roster for every speaker; XV-XIX only for the rare speech
    # whose link lacks an idPersona ("idPersona=xxx").
    for leg in sorted({m["leg"] for m in todo}):
        _ROSTERS[leg] = load_or_build_roster(leg, refresh=args.refresh_roster)

    os.makedirs(PROCESSED_DIR, exist_ok=True)
    rows = []
    if args.workers > 1:
        with cf.ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(_parse_one, m, args.overwrite) for m in todo]
            for i, fut in enumerate(cf.as_completed(futures), 1):
                rows.append(fut.result())
                if i % 200 == 0 or i == len(todo):
                    print(f"  parsed {i}/{len(todo)}")
    else:
        for i, m in enumerate(todo, 1):
            rows.append(_parse_one(m, args.overwrite))
            if i % 100 == 0 or i == len(todo):
                print(f"  parsed {i}/{len(todo)}")

    df = pd.DataFrame(rows)
    errors = df[df["status"] == "error"]
    for _, r in errors.iterrows():
        print(f"  ERROR {r['seduta_id']}: {r['error']}\n{r.get('trace', '')}")
    print(f"Parse done: {len(df) - len(errors)} written, {len(errors)} errors.")
    _merge_sitting_report(df)
    return df


def _merge_sitting_report(df: pd.DataFrame) -> None:
    """Keeps output/reports/html_sittings.csv as the latest row per sitting."""
    os.makedirs(HTML_REPORTS_DIR, exist_ok=True)
    path = os.path.join(HTML_REPORTS_DIR, "html_sittings.csv")
    if os.path.isfile(path):
        old = pd.read_csv(path, sep=";")
        df = pd.concat([old[~old["seduta_id"].isin(df["seduta_id"])], df], ignore_index=True)
    df = df.drop(columns=[c for c in ("trace",) if c in df.columns]).sort_values(["leg", "num"])
    df.to_csv(path + ".part", sep=";", index=False)
    os.replace(path + ".part", path)


def run_qa(legs: list[int]) -> None:
    path = os.path.join(HTML_REPORTS_DIR, "html_sittings.csv")
    if not os.path.isfile(path):
        print("No parse report yet; run the parse stage first.")
        return
    df = pd.read_csv(path, sep=";")
    df = df[df["leg"].isin(legs) & (df["status"] == "ok")]
    metas = pd.DataFrame(iter_metas(legs))
    summary = []
    unresolved = Counter()
    for leg in legs:
        d = df[df["leg"] == leg]
        m = metas[metas["leg"] == leg] if not metas.empty else metas
        methods = Counter()
        for js in d["link_methods"].dropna():
            methods.update(json.loads(js))
        for js in d["unresolved"].dropna():
            for label, n in json.loads(js).items():
                unresolved[(leg, label)] += n
        summary.append(
            {
                "leg": leg,
                "sittings_on_site": int((m["status"] != "missing").sum()) if not m.empty else 0,
                "final": int((m["status"] == "final").sum()) if not m.empty else 0,
                "draft": int((m["status"] == "draft").sum()) if not m.empty else 0,
                "partial_or_error": int(m["status"].isin(["partial", "error"]).sum()) if not m.empty else 0,
                "not_in_convocations_csv": int((~m["in_convocations_csv"].astype(bool) & (m["status"] != "missing")).sum()) if not m.empty else 0,
                "processed": len(d),
                "items": int(d["items"].sum()),
                "speech_items": int(d["speech_items"].sum()),
                "linked_items": int(d["linked_items"].sum()),
                "linked_share": round(d["linked_items"].sum() / max(1, d["speech_items"].sum()), 4),
                "sittings_fully_linked": int((d["linked_items"] == d["speech_items"]).sum()),
                "link_methods": json.dumps(dict(methods.most_common())),
            }
        )
    out = pd.DataFrame(summary)
    os.makedirs(HTML_REPORTS_DIR, exist_ok=True)
    out.to_csv(os.path.join(HTML_REPORTS_DIR, "html_summary.csv"), sep=";", index=False)
    pd.DataFrame(
        [{"leg": leg, "speaker": label, "speech_items": n} for (leg, label), n in unresolved.most_common()]
    ).to_csv(os.path.join(HTML_REPORTS_DIR, "html_unresolved_speakers.csv"), sep=";", index=False)
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(out.drop(columns=["link_methods"]).to_string(index=False))
    print(f"\nReports in {HTML_REPORTS_DIR}/ (html_summary.csv, html_sittings.csv, html_unresolved_speakers.csv)")


def check_missing(legs: list[int], include_drafts: bool) -> None:
    missing = [m for m in iter_metas(legs) if is_processable(m, include_drafts) and not os.path.isfile(processed_path(m))]
    for m in missing:
        print(f"{m['seduta_id']}\t{m['date']}\t{m['status']}\t{m['url']}\t{processed_path(m)}")
    drafts = [m for m in iter_metas(legs) if m.get("status") == "draft"]
    problems = [m for m in iter_metas(legs) if m.get("status") in ("partial", "error")]
    print(f"\nMissing processed outputs: {len(missing)}; drafts not processed: {0 if include_drafts else len(drafts)}; "
          f"partial/error downloads: {len(problems)}")
    for m in problems:
        print(f"  {m['seduta_id']}: {m['status']} {m.get('error', '')}")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def parse_args():
    parser = argparse.ArgumentParser(description="SemParlIT HTML pipeline (Camera, legislatures XIII-XIX).")
    parser.add_argument("stage", nargs="?", default="all", choices=["fetch", "parse", "qa", "all"])
    parser.add_argument("--legs", default=f"{HTML_LEGISLATURES[0]}-{HTML_LEGISLATURES[-1]}",
                        help="Legislatures, e.g. 13-19 or 15,19 (default: all).")
    parser.add_argument("--sittings", help="Only these sittings, e.g. s19_140,s13_001.")
    parser.add_argument("--sample", type=int, default=0, help="Fetch N random sittings per legislature (pilot runs).")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--overwrite", action="store_true", help="Re-parse even when the JSON is up to date.")
    parser.add_argument("--include-drafts", action="store_true", help="Also process provisional (bozza) reports.")
    parser.add_argument("--refetch", action="store_true", help="Download again even when cached.")
    parser.add_argument("--refetch-days", type=int, default=HTML_REFETCH_RECENT_DAYS,
                        help="Re-validate final reports younger than this many days.")
    parser.add_argument("--min-delay", type=float, default=HTML_REQUEST_MIN_DELAY_SECONDS,
                        help="Minimum seconds between HTTP requests.")
    parser.add_argument("--workers", type=int, default=1, help="Parallel parse workers.")
    parser.add_argument("--refresh-roster", action="store_true", help="Rebuild the XIII-XIV rosters from SPARQL.")
    parser.add_argument("--check-missing", action="store_true",
                        help="List final reports without a processed JSON and exit.")
    return parser.parse_args()


def main():
    args = parse_args()
    legs = parse_legs(args.legs)
    if args.check_missing:
        check_missing(legs, args.include_drafts)
        return
    if args.stage in ("fetch", "all"):
        known = KnownSittings(CONVOCATIONS_FILE, legs)
        run_fetch(args, legs, known)
    if args.stage in ("parse", "all"):
        run_parse(args, legs)
    if args.stage in ("qa", "all"):
        run_qa(legs)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
