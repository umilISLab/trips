"""Check the annotated corpus against the base corpus it was derived from.

Three things the RNG cannot check, all of which would silently corrupt the
`.ana` layer:

1. **Text fidelity** -- re-joining the tokens of a `<seg>` (honouring
   `@join="right"`) must give back the base corpus's `<seg>` text. This is the
   one that matters: annotation must not lose or alter a character of what a
   deputy said.
2. **Structural parity** -- the same `<u>`/`<seg>` ids, in the same order, with
   only the `.ana` infix added.
3. **Link resolution** -- every `@target` of every `<link>` points at an
   `xml:id` present in the same component (upstream's `check-links.xsl` does
   this corpus-wide, but needs Saxon).

Usage
-----
    python -m convert.audit_ana                    # whole corpus
    python -m convert.audit_ana --limit 200
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from lxml import etree

from .common import TEI_NS, XML_ID
from .annotate import TEI_DIR, ANA_DIR, ana_id

S = f"{{{TEI_NS}}}s"
W = f"{{{TEI_NS}}}w"
PC = f"{{{TEI_NS}}}pc"
SEG = f"{{{TEI_NS}}}seg"
U = f"{{{TEI_NS}}}u"
LINK = f"{{{TEI_NS}}}link"


def seg_text(seg) -> str:
    """The seg's text as its tokens spell it, `@join="right"` closing the gap.

    Inner `<w>`s of a multiword token are skipped: the surface form is already
    the outer element's text.
    """
    out = []
    for tok in seg.iter(W, PC):
        if tok.getparent().tag == W:
            continue
        out.append((tok.text or "", tok.get("join") == "right"))
    return " ".join("".join(t + ("" if j else " ") for t, j in out).split())


def check(pair) -> tuple[str, Counter, list[str]]:
    base_path, ana_path = pair
    problems = Counter()
    examples = []

    def note(kind, detail):
        problems[kind] += 1
        if len(examples) < 3:
            examples.append(f"{kind}: {detail}")

    try:
        base = etree.parse(base_path).getroot()
        ana = etree.parse(ana_path).getroot()
    except (OSError, etree.XMLSyntaxError) as error:
        note("invalid-xml", str(error))
        return os.path.basename(ana_path), problems, examples

    if ana.get(XML_ID) != ana_id(base.get(XML_ID)):
        note("component-id", ana.get(XML_ID))
    # Comparing sets alone misses reordered turns, or a segment moved from
    # one speaker to another. Check each group in its original order.
    turns = list(base.iter(U))
    annotated = list(ana.iter(U))
    if len(turns) != len(annotated):
        note("turn-count", (len(turns), len(annotated)))
    for u, au in zip(turns, annotated):
        if ana_id(u.get(XML_ID)) != au.get(XML_ID) or u.get("who") != au.get("who"):
            note("turn-or-speaker", u.get(XML_ID))
        segs, asegs = list(u.iter(SEG)), list(au.iter(SEG))
        if len(segs) != len(asegs):
            note("seg-count", u.get(XML_ID))
        for seg, aseg in zip(segs, asegs):
            sid = seg.get(XML_ID)
            if ana_id(sid) != aseg.get(XML_ID):
                note("seg-id-or-order", sid)
            if seg_text(aseg) != " ".join("".join(seg.itertext()).split()):
                note("text-differs", sid)

    # A dependency may point only to its own sentence or one of its tokens.
    for sentence in ana.iter(S):
        ids = {e.get(XML_ID) for e in sentence.iter(S, W, PC)}
        if None in ids:
            note("missing-id", sentence.get(XML_ID))
        for link in sentence.iter(LINK):
            targets = (link.get("target") or "").split()
            if len(targets) != 2:
                note("link-arity", targets)
            for target in targets:
                if not target.startswith("#") or target[1:] not in ids:
                    note("link-unresolved", target)

    return os.path.basename(ana_path), problems, examples


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tei-dir", default=TEI_DIR)
    ap.add_argument("--ana-dir", default=ANA_DIR)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args(argv)

    pairs = []
    for year in sorted(os.listdir(args.ana_dir)):
        d = os.path.join(args.ana_dir, year)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".ana.xml"):
                continue
            stem = fn[:-len(".ana.xml")]
            pairs.append((os.path.join(args.tei_dir, year, stem + ".xml"),
                          os.path.join(d, fn)))
    if args.limit:
        pairs = pairs[:args.limit]
    if not pairs:
        ap.error("no annotated components found")

    print(f"{len(pairs)} components", file=sys.stderr)
    total = Counter()
    bad = 0
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        for i, (name, problems, examples) in enumerate(ex.map(check, pairs, chunksize=4), 1):
            if problems:
                bad += 1
                total.update(problems)
                if bad <= 20:
                    print(f"\n{name}: {dict(problems)}", file=sys.stderr)
                    for e in examples:
                        print(f"    {e}", file=sys.stderr)
            if i % 200 == 0:
                print(f"\r{i}/{len(pairs)}", end="", file=sys.stderr, flush=True)

    print(f"\n{len(pairs)} components, {bad} with problems", file=sys.stderr)
    for kind, n in sorted(total.items()):
        print(f"  {kind}: {n:,}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
