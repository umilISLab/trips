"""Blocks not in Italian (reviewer 3: @xml:lang on non-Italian segments, and
their extent). A block with >= 15 word tokens is assigned language L when L's
function words make up >= 20% of its tokens and Italian ones < 5% (the rule of
english_blocks.py, extended to French, German and Latin). Everything else is
Italian. The same rule is meant for the converter, so that the counts reported
here are the @xml:lang counts of the TEI.

Writes language_blocks_summary.tsv (blocks per legislature and language) and
language_blocks.tsv (one row per non-Italian block). Read-only on the data.
"""
import csv
import json
import os
import re
import sys
import zipfile
from collections import Counter, defaultdict
from multiprocessing import Pool

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
import speeches_stats as ss  # noqa: E402

# the rule lives in the converter, so that these counts and the TEI @xml:lang agree
from convert.language import lang  # noqa: E402


def work(task):
    kind, ref = task
    if kind == "dir":
        sid = ss.dir_sid(ref)
        leg = ss._LEGS.get(sid) or ("regno_30" if sid.startswith("DC") else None)
        with open(os.path.join(ss.JSON_DIR, ref), encoding="utf-8") as fh:
            blocks = json.load(fh)
        name = ref
    else:
        zpath, member = ref.split("::", 1)
        leg = "repubblica_" + ss.ZIP_NAME.search(member).group("leg")
        if zpath not in ss._ZF:
            ss._ZF[zpath] = zipfile.ZipFile(zpath)
        with ss._ZF[zpath].open(member) as fh:
            blocks = json.load(fh)
        name = member.rsplit("/", 1)[-1]
    cnt, rows = Counter(), []
    for i, b in enumerate(blocks):
        if b.get("type") == "page-header":
            continue
        lg = lang(b.get("content"))
        if lg != "it":
            cnt[(b.get("type"), lg)] += 1
            rows.append((leg, name, i, b.get("page_number_in_pdf"), b.get("type"), lg, (b.get("content") or "")[:120]))
    return leg, cnt, rows


def main():
    legs = ss.load_legislatures()
    agg = defaultdict(Counter)
    out_rows = []
    with Pool(max(1, (os.cpu_count() or 2) - 2), initializer=ss._init, initargs=(legs,)) as pool:
        for leg, cnt, rows in pool.imap_unordered(work, ss.tasks(), chunksize=16):
            agg[leg].update(cnt)
            out_rows.extend(rows)
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "language_blocks.tsv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["legislature", "file", "block", "page", "type", "lang", "content"])
        w.writerows(sorted(out_rows))
    with open(os.path.join(here, "language_blocks_summary.tsv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["legislature", "type", "lang", "blocks"])
        for leg in ss.HIST_ORDER + ss.REP_ORDER:
            for (t, lg), n in sorted(agg.get(leg, {}).items()):
                w.writerow([leg, t, lg, n])
    tot = Counter()
    for leg, c in agg.items():
        per = "1848-1948" if not leg.startswith("repubblica") else "1948-2026"
        for (t, lg), n in c.items():
            tot[(per, lg)] += n
            tot[(per, t)] += n
    print(sorted(tot.items()))


if __name__ == "__main__":
    main()
