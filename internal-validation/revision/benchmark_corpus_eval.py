"""Evaluate the released corpus on the IPSA benchmark pages (R3: quality of this
corpus, per period; replaces the "no lower than" claim with a measurement).

The 31 Chamber pages of the IPSA benchmark (github.com/dhfbk/ipsa,
evaluation/data) are mapped to our sittings through md5(seduta_url), which is the
hash in the benchmark file name; the trailing number is the PDF page.

Text: the corpus output of the page is reconstructed exactly as trips'
evaluation.py does (page headers skipped, "SPEAKER. content" at each speaker
change), from the blocks of pages p-1..p+1, because blocks that run across a
page break are stored on the page where they start. The gold page is located in
that window by semi-global alignment (edlib HW, on normalised text), and CER/WER
are computed with jiwer on the matched span. Tesseract (IPSA's OCR, the TSV files
of the benchmark) is scored on the whole page, as in the original evaluation.

Tagging: bag-of-speakers per page with trips' rules (get_speakers_from_xml),
from the corpus blocks stored on page p. Ambiguous attributions are scored as
wrong (conservative), and also with the first candidate as trips did.

Usage: python benchmark_corpus_eval.py IPSA_DATA_DIR
Needs edlib and jiwer. Output: benchmark_corpus_pages.tsv, benchmark_corpus_summary.tsv
"""
import csv
import hashlib
import json
import os
import random
import re
import string
import sys
import zipfile
from collections import Counter, defaultdict

import edlib
import jiwer

ATT_KEYS = ("correct", "wrong", "ambiguous_incl", "ambiguous_excl", "unresolved", "no_label",
            "too_short", "not_found", "pres_total", "pres_correct")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from convert.metadata import republic_file_id  # noqa: E402
OUT = os.path.dirname(os.path.abspath(__file__))


def normalize_text(text):  # trips evaluation.py
    if not text:
        return ""
    text = text.lower()
    text = text.translate(str.maketrans("", "", string.punctuation + "«»—"))
    return re.sub(r"\s+", " ", text).strip()


def tesseract_text(tsv_path):
    lines = defaultdict(list)
    with open(tsv_path, encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if r["level"] == "5" and (r["text"] or "").strip():
                key = (int(r["block_num"]), int(r["par_num"]), int(r["line_num"]))
                lines[key].append(r["text"])
    text = "\n".join(" ".join(lines[k]) for k in sorted(lines))
    return re.sub(r"(?<=[a-zà-ù])-\n(?=[a-zà-ù])", "", text)


def reconstruct(blocks):  # trips evaluation.py, text for WER/CER
    parts, last = [], None
    for it in blocks:
        if it["type"] == "page-header":
            continue
        spk, content = it.get("speaker", "none"), it.get("content", "")
        if spk == last:
            if parts:
                parts.append(" " + content)
        else:
            if parts:
                parts.append("\n")
            parts.append(f"{spk}. {content}" if spk and spk not in ("none", "unknown") else content)
        last = spk
    return "".join(parts)


def speakers(blocks, ambiguous="wrong"):
    """trips' XML generation + get_speakers_from_xml, without the XML."""
    out, active = [], None
    for it in blocks:
        if it["type"] == "page-header":
            continue
        raw = it.get("speaker", "none")
        uris = it.get("speaker_uri") or ["none"]
        if len(uris) > 1 and ambiguous == "wrong":
            uri = "AMBIGUOUS"
        else:
            uri = uris[0]
        if raw and raw.lower() not in ("none", "unknown"):
            if uri != active:
                out.append("president" if "PRESIDENTE" in raw.upper() else uri.split("/")[-1])
                active = uri
        else:
            active = None
    return [s for s in out if s not in ("none", "unknown")]


def gold_speakers(xml_path):
    from lxml import etree
    root = etree.fromstring(open(xml_path, "rb").read())
    lst = []
    for el in root.findall(".//speech[@is_president='true']"):
        lst.append("president")
        el.getparent().remove(el)
    for el in root.findall(".//speech"):
        s = str(el.get("speaker") or "").split("/")[-1]
        if s and s not in ("none", "unknown"):
            lst.append(s)
    return lst


def gold_speeches(xml_path):
    """(persona id, is_president, text) for every <speech> of a gold page."""
    from lxml import etree
    root = etree.fromstring(open(xml_path, "rb").read(), etree.XMLParser(recover=True))
    out = []
    for el in root.iter("speech"):
        pid = str(el.get("speaker") or "").rstrip("/").split("/")[-1]
        out.append((pid, el.get("is_president") == "true", "".join(el.itertext())))
    return out


def attribution(xml_path, blocks, page, span_text_fn):
    """Speech-level check: locate each gold speech in the corpus text of pages
    p-1..p+1 (speaker labels included, as the gold text includes the heading) and
    compare the persona of the corpus block that holds the speech's opening.
    Returns a Counter of outcomes."""
    win_blocks = [b for b in blocks if page - 1 <= b["page_number_in_pdf"] <= page + 1 and b["type"] != "page-header"]
    pieces, offs, pos = [], [], 0
    for b in win_blocks:
        lab = b.get("speaker", "none") or "none"
        head = (lab + ". ") if lab.lower() not in ("none", "unknown") else ""
        t = normalize_text(head + b.get("content", ""))
        pieces.append(t)
        offs.append((pos, pos + len(t), b))
        pos += len(t) + 1
    win = " ".join(pieces)
    s0, e0 = span_text_fn(win)
    res = Counter()
    for pid, is_pres, text in gold_speeches(xml_path):
        g = normalize_text(text)
        if len(g) < 20:
            res["too_short"] += 1
            continue
        al = edlib.align(g, win[s0:e0 + 1], mode="HW", task="locations")
        s, e = al["locations"][0]
        s, e = s + s0, e + s0
        cover = Counter()
        for a, z, b in offs:
            ov = min(z, e + 1, s + 60) - max(a, s)  # block holding the speech's opening
            if ov > 0:
                cover[id(b)] += ov
        if not cover:
            res["not_found"] += 1
            continue
        best = max(offs, key=lambda o: cover.get(id(o[2]), 0))[2]
        label = best.get("speaker", "none") or "none"
        uris = [u.rstrip("/").split("/")[-1] for u in (best.get("speaker_uri") or ["none"]) if u != "none"]
        if label.lower() in ("none",):
            res["no_label"] += 1
        elif not uris:
            res["unresolved"] += 1
        elif len(uris) == 1:
            res["correct" if uris[0] == pid else "wrong"] += 1
        else:
            res["ambiguous_incl" if pid in uris else "ambiguous_excl"] += 1
        res["president" if is_pres else "member"] += 0  # keep keys
        if is_pres:
            res["pres_total"] += 1
            res["pres_correct"] += int(len(uris) == 1 and uris[0] == pid)
    return res


def period(leg):
    if leg.startswith("regno_"):
        n = int(leg.split("_")[1])
        return "1848-1860" if n <= 7 else ("1861-1924" if n <= 26 else "1924-1943")
    if leg in ("consulta_nazionale", "costituente"):
        return "1945-1948"
    return "1948-1996"


def load_sitting(uri_tail, date):
    p = os.path.join(ROOT, "speeches-json", f"{uri_tail}-{date}.json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    with zipfile.ZipFile(os.path.join(ROOT, "SemParlIT_leg01-12.zip")) as z:
        name = f"SemParlIT_leg01-12/{republic_file_id(uri_tail)}-{date}.json"
        return json.loads(z.read(name))


def boot_ci(vals, n=10000, seed=0):
    rnd = random.Random(seed)
    means = sorted(sum(rnd.choice(vals) for _ in vals) / len(vals) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n)]


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def main(ipsa):
    conv = list(csv.DictReader(open(os.path.join(ROOT, "convocations_merged.csv"), encoding="utf-8")))
    bydate = defaultdict(list)
    for r in conv:
        bydate[r["seduta_date"]].append(r)

    # Tesseract on all 60 pages: replication check of the published global figure
    tess_all = []
    for f in sorted(os.listdir(os.path.join(ipsa, "gold_standard"))):
        gold = open(os.path.join(ipsa, "gold_standard", f), encoding="utf-8").read()
        tsv = os.path.join(ipsa, "gold_standard_ocr", f.replace(".txt", ".tsv"))
        g, h = normalize_text(gold), normalize_text(tesseract_text(tsv))
        tess_all.append((jiwer.cer(g, h), jiwer.wer(g, h)))

    rows = []
    for f in sorted(os.listdir(os.path.join(ipsa, "gold_standard"))):
        m = re.match(r"camera-(\w+)-(\d{8})-([0-9a-f]{32})-(\d+)\.txt$", f)
        if not m:
            continue
        leg, date, h, page = m.group(1), m.group(2), m.group(3), int(m.group(4))
        hit = [r for r in bydate[date] if hashlib.md5(r["seduta_url"].encode()).hexdigest() == h]
        assert len(hit) == 1, f
        tail = hit[0]["seduta_uri"].rsplit("/", 1)[1]
        blocks = load_sitting(tail, date)

        gold = open(os.path.join(ipsa, "gold_standard", f), encoding="utf-8").read()
        g = normalize_text(gold)
        win = normalize_text(reconstruct([b for b in blocks if page - 1 <= b["page_number_in_pdf"] <= page + 1]))
        al = edlib.align(g, win, mode="HW", task="locations")
        s, e = al["locations"][0]
        while s > 0 and win[s - 1] != " ":
            s -= 1
        while e + 1 < len(win) and win[e + 1] != " ":
            e += 1
        hyp = win[s:e + 1].strip()
        c_cer, c_wer = jiwer.cer(g, hyp), jiwer.wer(g, hyp)

        tsv = os.path.join(ipsa, "gold_standard_ocr", f.replace(".txt", ".tsv"))
        t = normalize_text(tesseract_text(tsv))
        t_cer, t_wer = jiwer.cer(g, t), jiwer.wer(g, t)

        xml = os.path.join(ipsa, "gold_standard_xml", f.replace(".txt", ".xml"))
        tag = {}
        att = Counter()
        if os.path.exists(xml):
            def page_span(w, g=g):
                a = edlib.align(g, w, mode="HW", task="locations")["locations"][0]
                return a[0], a[1]
            att = attribution(xml, blocks, page, page_span)
            gs = Counter(gold_speakers(xml))
            on_page = [b for b in blocks if b["page_number_in_pdf"] == page]
            for mode in ("wrong", "first"):
                ps = Counter(speakers(on_page, mode))
                tag[mode] = (sum((gs & ps).values()), sum((ps - gs).values()), sum((gs - ps).values()))
        rows.append(dict(file=f, legislature=leg, period=period(leg), sitting=tail, page=page,
                         gold_chars=len(g), tess_cer=t_cer, tess_wer=t_wer, corpus_cer=c_cer, corpus_wer=c_wer,
                         **{f"{k}_{mode}": v for mode, tri in tag.items() for k, v in zip(("tp", "fp", "fn"), tri)},
                         **{f"att_{k}": att.get(k, 0) for k in ATT_KEYS}))

    with open(os.path.join(OUT, "benchmark_corpus_pages.tsv"), "w", newline="", encoding="utf-8") as fo:
        keys = sorted({k for r in rows for k in r}, key=lambda k: list(rows[0]).index(k) if k in rows[0] else 99)
        w = csv.DictWriter(fo, keys, delimiter="\t")
        w.writeheader()
        for r in rows:
            w.writerow({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in r.items()})

    summ = []
    # the five periods, the two strata reported in the paper (before 1948 / Republic), and all pages
    order = ["1848-1860", "1861-1924", "1924-1943", "1945-1948", "before-1948", "1948-1996", "all"]
    for per in order:
        rs = [r for r in rows if per == "all" or r["period"] == per
              or (per == "before-1948" and r["period"] != "1948-1996")]
        line = dict(period=per, pages=len(rs))
        for k in ("tess_cer", "tess_wer", "corpus_cer", "corpus_wer"):
            vals = [r[k] for r in rs]
            line[k] = sum(vals) / len(vals)
            lo, hi = boot_ci(vals)
            line[k + "_ci"] = f"{lo:.3f}-{hi:.3f}"
        for mode in ("wrong", "first"):
            tr = [r for r in rs if f"tp_{mode}" in r]
            tp, fp, fn = (sum(r[f"{x}_{mode}"] for r in tr) for x in ("tp", "fp", "fn"))
            p, rc, f1 = prf(tp, fp, fn)
            line.update({f"tag_pages": len(tr), f"P_{mode}": p, f"R_{mode}": rc, f"F1_{mode}": f1})
        for k in ATT_KEYS:
            line[f"att_{k}"] = sum(r.get(f"att_{k}", 0) for r in rs)
        scored = sum(line[f"att_{k}"] for k in ("correct", "wrong", "ambiguous_incl", "ambiguous_excl", "unresolved", "no_label"))
        line["att_scored"] = scored
        line["att_accuracy"] = line["att_correct"] / scored if scored else 0.0
        summ.append(line)
    with open(os.path.join(OUT, "benchmark_corpus_summary.tsv"), "w", newline="", encoding="utf-8") as fo:
        w = csv.DictWriter(fo, list(summ[0]), delimiter="\t")
        w.writeheader()
        for r in summ:
            w.writerow({k: (f"{v:.3f}" if isinstance(v, float) else v) for k, v in r.items()})
    print("Tesseract, all 60 benchmark pages: CER %.3f WER %.3f" % (
        sum(c for c, _ in tess_all) / len(tess_all), sum(w_ for _, w_ in tess_all) / len(tess_all)))
    for r in summ:
        print({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})


if __name__ == "__main__":
    main(sys.argv[1])
