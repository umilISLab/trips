"""Speaker attributions of the Republic (1948-2026) checked against the register.

The 1848-1948 corpus was audited by `convert.audit_persons` (PLAN 1.2 B): an
utterance dated outside every mandate and office of its persona cannot be
theirs. This is the same check for the SemParlIT zips, at day precision, plus a
second, independent signal: whether the printed speaker label names the persona
at all.

For every speech block with exactly one persona (`speaker_uri`):
  outside   the sitting date falls outside every Chamber or Senate mandate and
            government office of the persona (`camera_register.cache.json` plus
            `register_supplement.json`), with SLACK_DAYS of tolerance;
  mismatch  the label, once role words are removed, still names someone
            ("PRESIDENTE GRONCHI", "TRABUCCHI") but none of the persona's
            surname tokens.
Both together are strong evidence of a wrong link; `outside` alone can be a gap
in the register (Gentiloni and Draghi offices, XIX Senate mandates, non-members
such as guests), and `mismatch` alone a spelling variant or a namesake.

Writes republic_attribution_audit.tsv (one row per persona x printed label with
any flag) and prints a summary per legislature. Read-only on the data.
Usage: python republic_attribution_audit.py
"""
import csv
import datetime as dt
import json
import os
import re
import sys
import unicodedata
import zipfile
from collections import Counter, defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from convert.common import OPEN  # noqa: E402

ZIPS = [os.path.join(ROOT, "SemParlIT_leg01-12.zip"), os.path.join(ROOT, "SemParlIT_leg13-19.zip")]
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "republic_attribution_audit.tsv")
SLACK_DAYS = 60
STEM = re.compile(r"/s(\d{2})\d{4}-(\d{8})\.json$")
ROLE_WORDS = set("""IL LA LO I GLI LE DEL DELLA DELLO DEI DEGLI DELLE DI DA PER E AL ALLA ALLO AI AGLI ALLE
ON ONOREVOLE SIG SIGNOR SENATORE SENATORI DEPUTATO DEPUTATA PRESIDENTE VICEPRESIDENTE VICE PRESIDENZA
MINISTRO MINISTRA SOTTOSEGRETARIO SOTTOSEGRETARIA SOTTOSEGRETERIO VICEMINISTRO STATO SEGRETARIO
SEGRETARIA QUESTORE RELATORE RELATRICE COMMISSIONE CONSIGLIO MINISTRI GOVERNO SINDACO GRUPPO
ALTRI ED AFFARI ESTERI INTERNO GIUSTIZIA FINANZE TESORO DIFESA SANITA LAVORO PREVIDENZA SOCIALE
PUBBLICA ISTRUZIONE AGRICOLTURA FORESTE TRASPORTI INDUSTRIA COMMERCIO ARTIGIANATO BILANCIO
PROGRAMMAZIONE ECONOMICA ECONOMIA RAPPORTI CON IL PARLAMENTO MAGGIORANZA MINORANZA""".split())


def norm(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").upper()


def words(s):
    return re.findall(r"[A-Z]+", norm(s))


def load_register():
    reg = json.load(open(os.path.join(ROOT, "camera_register.cache.json"), encoding="utf-8"))
    sup_path = os.path.join(ROOT, "register_supplement.json")
    sup = json.load(open(sup_path, encoding="utf-8")) if os.path.exists(sup_path) else {}
    periods = defaultdict(list)
    for src in (reg, sup):
        for uri, ms in (src.get("mandates") or {}).items():
            periods[uri] += [(m["from"], m["to"]) for m in ms]
        for uri, gs in (src.get("government") or {}).items():
            periods[uri] += [(g["from"], g["to"]) for g in gs]
    return periods, sup.get("names", {})


def surnames():
    """{persona_uri: set of surname tokens} from dati.camera.it, the supplement and Wikidata."""
    out = defaultdict(set)
    for uri, r in json.load(open(os.path.join(ROOT, "camera_persons.cache.json"), encoding="utf-8")).items():
        if r and r.get("cognome"):
            out[uri] |= {w for w in words(r["cognome"]) if len(w) > 2}
    wd = json.load(open(os.path.join(ROOT, "wikidata_persons.cache.json"), encoding="utf-8"))
    for r in json.load(open(os.path.join(ROOT, "wikidata_matches.json"), encoding="utf-8")):
        q = (r.get("wikidata_uri") or "").rsplit("/", 1)[-1]
        e = wd.get(q) or {}
        if e.get("surname"):
            out[r["camera_uri"]] |= {w for w in words(e["surname"]) if len(w) > 2}
    return out


def shift(ymd, days):
    if ymd == OPEN:
        return ymd
    d = dt.date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])) + dt.timedelta(days=days)
    return d.strftime("%Y%m%d")


def main():
    periods, sup_names = load_register()
    sur = surnames()
    for uri, r in sup_names.items():
        if r.get("surname"):
            sur[uri] |= {w for w in words(r["surname"]) if len(w) > 2}
    stats = defaultdict(Counter)
    rows = defaultdict(lambda: {"n": 0, "outside": 0, "mismatch": 0, "both": 0, "first": None, "last": None})
    for zp in ZIPS:
        with zipfile.ZipFile(zp) as zf:
            for name in zf.namelist():
                m = STEM.search(name)
                if not m:
                    continue
                leg, date = m.group(1), m.group(2)
                for b in json.loads(zf.read(name)):
                    uris = [u for u in (b.get("speaker_uri") or []) if u and u != "none"]
                    if b.get("type") != "text" or len(uris) != 1:
                        continue
                    uri, label = uris[0], (b.get("speaker") or "").strip()
                    ps = periods.get(uri, ())
                    outside = not any(shift(a, -SLACK_DAYS) <= date <= shift(z, SLACK_DAYS) for a, z in ps)
                    named = [w for w in words(label) if w not in ROLE_WORDS and len(w) > 2]
                    mismatch = bool(named) and bool(sur.get(uri)) and not (set(named) & sur[uri])
                    s = stats[leg]
                    s["blocks"] += 1
                    s["outside"] += outside
                    s["mismatch"] += mismatch
                    s["both"] += outside and mismatch
                    if outside or mismatch:
                        r = rows[(uri, label, leg)]
                        r["n"] += 1
                        r["outside"] += outside
                        r["mismatch"] += mismatch
                        r["both"] += outside and mismatch
                        r["first"] = min(r["first"] or date, date)
                        r["last"] = max(r["last"] or date, date)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["persona", "label", "legislature", "blocks", "outside", "mismatch", "both",
                    "first", "last", "persona_surname", "has_periods"])
        for (uri, label, leg), r in sorted(rows.items(), key=lambda kv: (-kv[1]["both"], -kv[1]["n"])):
            w.writerow([uri.rsplit("/", 1)[-1], label, leg, r["n"], r["outside"], r["mismatch"], r["both"],
                        r["first"], r["last"], " ".join(sorted(sur.get(uri, ()))), int(bool(periods.get(uri)))])
    print(f"{'leg':>4} {'blocks':>9} {'outside':>8} {'mismatch':>9} {'both':>7}  (% both)")
    tot = Counter()
    for leg in sorted(stats):
        s = stats[leg]
        tot.update(s)
        print(f"{leg:>4} {s['blocks']:>9,} {s['outside']:>8,} {s['mismatch']:>9,} {s['both']:>7,}  "
              f"({100 * s['both'] / s['blocks']:.2f}%)")
    print(f"{'all':>4} {tot['blocks']:>9,} {tot['outside']:>8,} {tot['mismatch']:>9,} {tot['both']:>7,}  "
          f"({100 * tot['both'] / tot['blocks']:.2f}%)")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
