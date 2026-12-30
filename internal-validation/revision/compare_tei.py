"""Compare the merged TEI corpus with the two corpora it replaces.

For every component of NEW (ParlaMint-IT-CD.TEI-all), find the component of the
same name in the old corpora (ParlaMint-IT-CD.TEI for 1848-1948,
ParlaMint-IT-CD.TEI-rep for 1948-2026) and compare what the linguistic
annotation depends on: the sequence of (seg xml:id, seg text) inside <u>, as
convert.annotate reads it. A component whose sequence is unchanged can reuse its
CoNLL-U; the others must be annotated again.

Also reports components only in NEW or only in OLD, and the <u> totals.
Usage: python compare_tei.py [NEW] ; writes compare_tei.tsv (differing components).
"""
import os
import sys
from concurrent.futures import ProcessPoolExecutor

from lxml import etree

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
NS = "{http://www.tei-c.org/ns/1.0}"
XID = "{http://www.w3.org/XML/1998/namespace}id"
OLD = [os.path.join(ROOT, "ParlaMint-IT-CD.TEI"), os.path.join(ROOT, "ParlaMint-IT-CD.TEI-rep")]


def components(d):
    out = {}
    for y in os.listdir(d):
        p = os.path.join(d, y)
        if y.isdigit() and os.path.isdir(p):
            for f in os.listdir(p):
                if f.startswith("ParlaMint-IT-CD_") and f.endswith(".xml"):
                    out[f] = os.path.join(p, f)
    return out


def segs(path):
    tree = etree.parse(path)
    out, n_u = [], 0
    for u in tree.iter(NS + "u"):
        n_u += 1
        for s in u.iter(NS + "seg"):
            out.append((s.get(XID), " ".join("".join(s.itertext()).split())))
    return out, n_u


def compare(pair):
    name, new, old = pair
    a, ua = segs(new)
    b, ub = segs(old)
    if a == b:
        return name, "same", ua, ub, ""
    first = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    detail = f"segs {len(a)} vs {len(b)}; first difference at {first}: " + \
             (f"{a[first][0]} vs {b[first][0]}" if first < min(len(a), len(b)) else "length")
    return name, "differs", ua, ub, detail


def main():
    new_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "ParlaMint-IT-CD.TEI-all")
    new = components(new_dir)
    old = {}
    for d in OLD:
        old.update(components(d))
    pairs = [(n, new[n], old[n]) for n in sorted(new) if n in old]
    only_new = sorted(set(new) - set(old))
    only_old = sorted(set(old) - set(new))
    res = []
    with ProcessPoolExecutor(max_workers=3) as ex:
        res = list(ex.map(compare, pairs, chunksize=64))
    diff = [r for r in res if r[1] != "same"]
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "compare_tei.tsv")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("component\tstatus\tu_new\tu_old\tdetail\n")
        for r in diff:
            fh.write("\t".join(map(str, r)) + "\n")
        for n in only_new:
            fh.write(f"{n}\tonly_new\t\t\t\n")
        for n in only_old:
            fh.write(f"{n}\tonly_old\t\t\t\n")
    print(f"new {len(new)}, old {len(old)}, compared {len(pairs)}, same {len(res) - len(diff)}, "
          f"differ {len(diff)}, only new {len(only_new)} {only_new[:4]}, only old {len(only_old)} {only_old[:4]}")
    print(f"<u>: new {sum(r[2] for r in res)} vs old {sum(r[3] for r in res)} over the compared components")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
