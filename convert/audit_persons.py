"""Audit @who attributions against the dati.camera mandate register (PLAN 1.2).

The corpus resolves each printed speaker label to a dati.camera persona URI,
and that registry records exactly when each persona held a parliamentary
mandate. An utterance attributed to a persona *outside* every mandate they
ever held cannot be theirs: the speaker resolution matched the wrong person,
almost always a namesake elsewhere in the 5,557-strong registry.

This is the primary signal because the mandate register is authoritative and
independent of us. Wikidata lifespans are used only as a weak corroborating
check for personas the registry gives no mandate for -- an earlier version of
this audit had it the other way round and wrongly blamed the Wikidata links
for what are speaker-resolution errors.

Usage:
    python -m convert.audit_persons                 # full report
    python -m convert.audit_persons --refresh-scan  # after regenerating TEI
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from collections import Counter, defaultdict

from .camera import title_name

# Years of tolerance around a mandate period. A mandate ends when the
# legislature is dissolved, but the last sittings of that legislature can fall
# just after the recorded end date (and the first just before the start), so a
# one-year margin keeps those from being reported.
SLACK = 1

WHO_RE = re.compile(rb'who="#([^"]+)"')
DATE_RE = re.compile(r"_(\d{4})-(\d{2})-(\d{2})")


def scan_speaking_years(tei_dir: str, cache_path: str | None = None,
                        refresh: bool = False) -> dict[str, dict[int, int]]:
    """{person_id: {year: utterance_count}} over the component files.

    Cached: the scan reads every component, so re-runs of the audit reuse it
    unless --refresh-scan is given.
    """
    if cache_path and os.path.exists(cache_path) and not refresh:
        with open(cache_path, encoding="utf-8") as fh:
            return {p: {int(y): n for y, n in v.items()}
                    for p, v in json.load(fh).items()}
    span: dict[str, Counter] = defaultdict(Counter)
    n = 0
    for root, _dirs, files in os.walk(tei_dir):
        for name in sorted(files):
            m = DATE_RE.search(name)
            if not name.endswith(".xml") or not m:
                continue
            year = int(m.group(1))
            with open(os.path.join(root, name), "rb") as fh:
                for w in WHO_RE.findall(fh.read()):
                    span[w.decode("utf-8")][year] += 1
            n += 1
            if n % 2000 == 0:
                print(f"  scanned {n} components")
    out = {p: dict(ys) for p, ys in span.items()}
    if cache_path:
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(out, fh)
    return out


def _norm(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", s.lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z ]", " ", s).split())


def names_agree(registry: str | None, wikidata: str | None) -> bool | None:
    """True/False, or None when the comparison is not possible.

    Tolerates compound and married surnames ("Jervolino" vs "De Unterrichter
    Jervolino") and spelling variants that share a token.
    """
    a, b = _norm(registry), _norm(wikidata)
    if not a or not b:
        return None
    if a == b or a in b or b in a:
        return True
    return bool(set(a.split()) & set(b.split()))


def _year(value: str | None) -> int | None:
    if not value:
        return None
    m = re.match(r"^(-?\d{3,4})", value)
    return int(m.group(1)) if m else None


def audit(root: str, tei_dir: str, scan: bool = True,
          refresh_scan: bool = False) -> list[dict]:
    def _load(name):
        with open(os.path.join(root, name), encoding="utf-8") as fh:
            return json.load(fh)

    cam = _load("camera_persons.cache.json")
    wd_cache = _load("wikidata_persons.cache.json")
    mandates = _load("camera_mandates.cache.json")
    qid_of = {r["camera_uri"]: r.get("wikidata_uri")
              for r in _load("wikidata_matches.json")
              if r.get("wikidata_uri") not in (None, "none", "")}
    years = scan_speaking_years(
        tei_dir, os.path.join(root, "person_spans.cache.json"),
        refresh=refresh_scan) if scan else {}

    findings = []
    for uri, reg in cam.items():
        pid = uri.rsplit("/", 1)[-1]
        per_year = years.get(pid)
        if not per_year:
            continue
        total = sum(per_year.values())
        reg_name = " ".join(filter(None, (title_name(reg.get("cognome")),
                                          title_name(reg.get("nome")))))
        spans = [tuple(s) for s in mandates.get(uri) or []]

        if spans:
            # SLACK absorbs the gap between a mandate's end and the last
            # sitting of that legislature, and the reverse at its start.
            ok = [(a - SLACK, b + SLACK) for a, b in spans]
            bad = {y: n for y, n in per_year.items()
                   if not any(a <= y <= b for a, b in ok)}
            if not bad:
                continue
            served = ", ".join(f"{a}-{b}" for a, b in sorted(spans))
            # Years outside the persona's whole career envelope are strong
            # evidence of a different person. Years merely falling in a gap
            # *between* two of their own mandates are weak: the register is
            # not always complete for the Kingdom period, and a deputy who
            # speaks either side of the gap plainly sat through it.
            lo = min(a for a, _ in ok)
            hi = max(b for _, b in ok)
            outside = {y: n for y, n in bad.items() if y < lo or y > hi}
            if outside:
                bad, kind = outside, "outside-career"
                evidence = f"career {lo + SLACK}-{hi - SLACK}; periods {served}"
            else:
                kind = "mandate-gap"
                evidence = f"gap between own periods {served}"
        else:
            # No mandate on record (ministers who were never deputies, royal
            # appointees, ...). Fall back to the Wikidata lifespan, which can
            # only prove the *impossible* cases.
            qid = qid_of.get(uri)
            wd = wd_cache.get(qid) if qid else None
            if not wd:
                continue
            birth, death = _year(wd.get("birth")), _year(wd.get("death"))
            bad = {y: n for y, n in per_year.items()
                   if (death and y > death + SLACK) or (birth and y < birth)}
            if not bad:
                continue
            evidence = f"no mandate on record; Wikidata life {birth or '?'}-{death or '?'}"
            kind = "outside-lifespan"

        findings.append({
            "pid": pid, "registry": reg_name, "evidence": evidence, "kind": kind,
            "speaks": f"{min(per_year)}-{max(per_year)}",
            "bad_years": ",".join(str(y) for y in sorted(bad)[:12]),
            "bad_utterances": sum(bad.values()), "utterances": total,
        })
    return findings


def main(argv=None):
    import argparse

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)

    ap = argparse.ArgumentParser(prog="python -m convert.audit_persons")
    ap.add_argument("--root", default=root)
    ap.add_argument("--tei-dir", default=os.path.join(root, "ParlaMint-IT-CD.TEI"))
    ap.add_argument("--out", default=os.path.join(
        root, "internal-validation", "person-match-audit.tsv"))
    ap.add_argument("--no-scan", action="store_true",
                    help="skip the TEI scan (nothing to audit without it)")
    ap.add_argument("--refresh-scan", action="store_true",
                    help="re-scan the components instead of using the cache")
    args = ap.parse_args(argv)

    findings = audit(args.root, args.tei_dir, scan=not args.no_scan,
                     refresh_scan=args.refresh_scan)
    order = {"outside-career": 0, "outside-lifespan": 1, "mandate-gap": 2}
    findings.sort(key=lambda f: (order.get(f["kind"], 9), -f["bad_utterances"]))
    for kind in order:
        rows = [f for f in findings if f["kind"] == kind]
        if rows:
            print(f"{kind:17} {len(rows):4} personas, "
                  f"{sum(f['bad_utterances'] for f in rows):6} utterances")
    print(f"{'TOTAL':17} {len(findings):4} personas, "
          f"{sum(f['bad_utterances'] for f in findings):6} utterances")
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("kind\tperson\tregistry_name\tspeaks\tbad_utterances\t"
                 "utterances\tbad_years\tevidence\n")
        for f in findings:
            fh.write(f"{f['kind']}\t{f['pid']}\t{f['registry']}\t{f['speaks']}\t"
                     f"{f['bad_utterances']}\t{f['utterances']}\t"
                     f"{f['bad_years']}\t{f['evidence']}\n")
    print(f"report -> {args.out}")

    print("\n--- strongest evidence: speeches outside the whole career ---")
    for f in [x for x in findings if x["kind"] == "outside-career"][:20]:
        print(f"  {f['bad_utterances']:6}/{f['utterances']:<6} {f['pid']:9} "
              f"{f['registry']:28} speaks {f['speaks']:10} [{f['evidence'][:52]}]")


if __name__ == "__main__":
    main()
