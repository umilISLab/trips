"""Figure for reviewer 1: source scan vs conventional OCR vs the corpus.

Three page regions of the IPSA benchmark on which conventional OCR visibly fails
(1891, 1914, 1938). For each: the scan; the Tesseract output distributed with the
benchmark for the same region, in the order in which Tesseract returns its lines
(block, paragraph, line), which is the order of the IPSA text; and the corpus
elements holding that text (type, printed speaker, linked persona), cut at the
first and last words of the region.

The three regions were chosen among the 31 Chamber pages of the benchmark as
those with the largest gap between Tesseract and the corpus whose corpus text,
compared word by word with the scan, has no error.

Usage: python fig_examples.py IPSA_DATA_DIR OUT.pdf      (needs Pillow, matplotlib)
"""
import csv
import os
import sys
import textwrap

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from PIL import Image  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchmark_corpus_eval as B  # noqa: E402

# file stem, sitting id, date, crop box (px of the benchmark image), label,
# first and last words of the region in the corpus text
EXAMPLES = [
    ("camera-regno_17-18910309-68f73d9db0e59fdd29e9bbe4ac6e4dcf-10", "sr17027", "18910309",
     (95, 3394, 1395, 4305), "(a) 9 March 1891, XVII legislature of the Kingdom of Italy",
     "questo infelice disegno di legge", "avrebbe potuto partecipare"),
    ("camera-regno_24-19140302-1c41c3bce4fa2ebe93b52e82dbbb483f-12", "sr24048", "19140302",
     (1500, 1025, 2725, 1708), "(b) 2 March 1914, XXIV legislature of the Kingdom of Italy",
     "Sono così esaurite", "di provvedere alla"),
    ("camera-regno_29-19381207-f1cb618d236f6c7c6c7828957b3018c9-17", "sr29142", "19381207",
     (1500, 1995, 2745, 3082), "(c) 7 December 1938, XXIX legislature of the Kingdom of Italy",
     "Procediamo alla votazione segreta sui seguenti", "riviste ed altro; (2497)"),
]


def tess_lines(tsv, box):
    """Tesseract lines whose words fall in the box, in Tesseract's own order."""
    x0, y0, x1, y1 = box
    lines, order = {}, []
    with open(tsv, encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if r["level"] != "5" or not (r["text"] or "").strip():
                continue
            cx = int(r["left"]) + int(r["width"]) / 2
            cy = int(r["top"]) + int(r["height"]) / 2
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                key = (int(r["block_num"]), int(r["par_num"]), int(r["line_num"]))
                if key not in lines:
                    lines[key] = []
                    order.append(key)
                lines[key].append(r["text"])
    return [" ".join(lines[k]) for k in order]


def corpus_elements(blocks, page, start, end):
    """Corpus elements from the one containing `start` to the one containing `end`
    (pages p-1..p+1, page headers excluded), cut at the two phrases."""
    win = [b for b in blocks if page - 1 <= b["page_number_in_pdf"] <= page + 1 and b["type"] != "page-header"]
    i = next(k for k, b in enumerate(win) if start in b["content"])
    j = next(k for k, b in enumerate(win[i:], i) if end in b["content"])
    res = []
    for k in range(i, j + 1):
        c = win[k]["content"]
        a = c.index(start) if k == i else 0
        e = c.index(end) + len(end) if k == j else len(c)
        res.append((win[k], ("[…] " if a > 0 else "") + c[a:e] + (" […]" if e < len(c) else "")))
    return res


def describe(b):
    t = b.get("type")
    spk = b.get("speaker") or "none"
    uris = [u.rsplit("/", 1)[-1] for u in (b.get("speaker_uri") or []) if u and u != "none"]
    if t == "text" and spk.lower() != "none":
        who = uris[0] if len(uris) == 1 else ("ambiguous: " + ", ".join(uris) if uris else "unresolved")
        return f"{t} · {spk} → {who}"
    return t


def main(ipsa, out):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 6})
    W, img_w, txt_w, gap = 7.2, 2.45, 2.3, 0.07
    rows = []
    for stem, sid, date, box, label, start, end in EXAMPLES:
        img = Image.open(os.path.join(ipsa, "gold_standard_jpg", stem + ".txt.jpg")).crop(box)
        page = int(stem.rsplit("-", 1)[1])
        lines = tess_lines(os.path.join(ipsa, "gold_standard_ocr", stem + ".tsv"), box)
        tess = "\n".join(textwrap.fill(l, 61, subsequent_indent="  ") for l in lines)
        body = [(describe(b), textwrap.fill(text, 54)) for b, text in
                corpus_elements(B.load_sitting(sid, date), page, start, end)]
        n_lines = max(tess.count("\n") + 1, sum(2 + t.count("\n") for _, t in body))
        h = max(img_w * img.height / img.width, n_lines * 4.6 * 1.2 / 72 + 0.15)
        rows.append((img, label, tess, body, h))
    lab_h, pad = 0.2, 0.12
    H = sum(r[4] + lab_h + pad for r in rows) + 0.05
    fig = plt.figure(figsize=(W, H))
    y = H
    for img, label, tess, body, h in rows:
        y -= lab_h
        fig.text(0.05 / W, (y + 0.05) / H, label, fontsize=7, fontweight="bold", va="bottom")
        top = y
        ih = img_w * img.height / img.width
        ax = fig.add_axes([0.05 / W, (top - ih) / H, img_w / W, ih / H])
        ax.imshow(img, cmap="gray", interpolation="lanczos")
        ax.set_xticks([]); ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_color("#999999"); sp.set_linewidth(0.5)
        x1 = 0.05 + img_w + gap
        ax = fig.add_axes([x1 / W, (top - h) / H, txt_w / W, h / H]); ax.axis("off")
        ax.text(0, 1, "Conventional OCR (Tesseract, from IPSA)", fontsize=6, fontweight="bold",
                color="#555555", va="top", transform=ax.transAxes)
        ax.text(0, 1 - 0.14 / h, tess, fontsize=4.6, family="DejaVu Sans Mono", va="top",
                transform=ax.transAxes, linespacing=1.2)
        x2 = x1 + txt_w + gap
        ax = fig.add_axes([x2 / W, (top - h) / H, (W - x2 - 0.02) / W, h / H]); ax.axis("off")
        ax.text(0, 1, "This corpus (JSON elements)", fontsize=6, fontweight="bold", color="#555555",
                va="top", transform=ax.transAxes)
        yy = 1 - 0.14 / h
        step = 4.6 * 1.2 / 72 / h
        for head, text in body:
            ax.text(0, yy, head, fontsize=4.6, family="DejaVu Sans Mono", fontweight="bold", color="#1f4e99",
                    va="top", transform=ax.transAxes)
            yy -= step
            ax.text(0.03, yy, text, fontsize=4.6, family="DejaVu Sans Mono", va="top", transform=ax.transAxes,
                    linespacing=1.2)
            yy -= step * (text.count("\n") + 1) + step * 0.4
        y = top - h - pad
    fig.savefig(out, dpi=400)
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
