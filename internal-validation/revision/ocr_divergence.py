"""Audit of the generative structuring step (reviewer 3): how far does the final
JSON text depart from the dots.ocr transcription it was derived from?

For every page p of every sitting we compare word multisets (lower-cased
Unicode word tokens):
  dropped(p)  = share of the dots.ocr tokens of page p that have no counterpart
                in the JSON text of pages p-1..p+1   (text lost by the VLM)
  inserted(p) = share of the JSON tokens of page p that have no counterpart in
                the dots.ocr text of pages p-1..p+1  (text added or rewritten)
The +-1 page window absorbs the cross-page merging done in post-processing;
multisets make the measure insensitive to reordering and to speaker labels
moving from the text into the `speaker` field (a few tokens per page).

Covers 1848-1948 (speeches-json + ocr/ + ocr-r30/) and Republic I-XII
(SemParlIT_leg01-12.zip + ocr/s01..s12). XIII-XIX are HTML-derived: no OCR.
Writes ocr_divergence_pages.tsv (one row per page) and prints a per-period
summary. Read-only on the data.
"""
import json, os, re, sys, glob, csv, zipfile
from collections import Counter, defaultdict
from multiprocessing import Pool

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
import speeches_stats as ss  # noqa: E402
from convert.metadata import republic_seduta_id  # noqa: E402

WORD = re.compile(r"[^\W_]+", re.UNICODE)
OUT = os.path.join(os.path.dirname(__file__), "ocr_divergence_pages.tsv")
OCR_DIRS = [os.path.join(ROOT, "ocr"), os.path.join(ROOT, "ocr-r30")]
REP_ZIP = os.path.join(ROOT, "SemParlIT_leg01-12.zip")


def toks(s):
    s = re.sub(r"<[^>]+>", " ", s or "")         # dots.ocr renders tables as HTML
    s = re.sub(r"-\s*\n\s*", "", s)              # hyphenation at line ends
    return Counter(w.lower() for w in WORD.findall(s))


def ocr_dir_for(sid_date):
    for d in OCR_DIRS:
        p = os.path.join(d, sid_date)
        if os.path.isdir(p):
            return p
    return None


def compare(blocks, odir):
    json_p = defaultdict(Counter)
    table_p = set()
    for b in blocks:
        p = b.get("page_number_in_pdf")
        if isinstance(p, int):
            json_p[p].update(toks(b.get("content")))
            if b.get("type") == "table":
                table_p.add(p)
    ocr_p = {}
    for f in os.listdir(odir):
        if f.endswith(".txt") and f[:-4].isdigit():
            with open(os.path.join(odir, f), encoding="utf-8", errors="replace") as fh:
                ocr_p[int(f[:-4])] = toks(fh.read())
    rows = []
    for p in sorted(set(ocr_p) | set(json_p)):
        o = ocr_p.get(p, Counter())
        j = json_p.get(p, Counter())
        jw = json_p.get(p - 1, Counter()) + j + json_p.get(p + 1, Counter())
        ow = ocr_p.get(p - 1, Counter()) + o + ocr_p.get(p + 1, Counter())
        no, nj = sum(o.values()), sum(j.values())
        dropped = sum((o - jw).values()) / no if no else None
        inserted = sum((j - ow).values()) / nj if nj else None
        rows.append((p, no, nj, dropped, inserted, int(p in table_p)))
    return rows


def work(task):
    kind, ref = task
    if kind == "dir":
        name = ref[:-len(".json")]
        sid = ss.dir_sid(ref)
        leg = ss._LEGS.get(sid) or ("regno_30" if sid.startswith("DC") else None)
        key = f"{sid}_00-{name.rsplit('-', 1)[1]}"  # OCR folders keep the pipeline's '_00'
        with open(os.path.join(ss.JSON_DIR, ref), encoding="utf-8") as fh:
            blocks = json.load(fh)
    else:
        zpath, member = ref.split("::", 1)
        m = ss.ZIP_NAME.search(member)
        if int(m.group("leg")) > 12:
            return None
        leg = "repubblica_" + m.group("leg")
        key = f"{m['sid']}_00-{m['date']}"  # OCR folder written by trips since 5887349
        if ocr_dir_for(key) is None:  # earlier OCR runs named the folder by seduta id
            key = f"{republic_seduta_id(m['sid'])}_00-{m['date']}"
        if zpath not in ss._ZF:
            ss._ZF[zpath] = zipfile.ZipFile(zpath)
        with ss._ZF[zpath].open(member) as fh:
            blocks = json.load(fh)
    odir = ocr_dir_for(key)
    if odir is None:
        return (leg, key, None)
    return (leg, key, compare(blocks, odir))


def main():
    legs = ss.load_legislatures()
    todo = [t for t in ss.tasks() if t[0] == "dir" or t[1].startswith(REP_ZIP)]
    missing = Counter()
    with open(OUT, "w", newline="", encoding="utf-8") as fh, \
            Pool(max(1, (os.cpu_count() or 2) - 2), initializer=ss._init, initargs=(legs,)) as pool:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["legislature", "sitting", "page", "ocr_tokens", "json_tokens", "dropped", "inserted",
                    "has_table"])
        for i, r in enumerate(pool.imap_unordered(work, todo, chunksize=8), 1):
            if r is None:
                continue
            leg, key, rows = r
            if rows is None:
                missing[leg] += 1
                continue
            for p, no, nj, d, ins, tab in rows:
                w.writerow([leg, key, p, no, nj,
                            "" if d is None else f"{d:.4f}", "" if ins is None else f"{ins:.4f}", tab])
            if i % 2000 == 0:
                print(f"  {i:,}/{len(todo):,}", file=sys.stderr)
    print("sittings without OCR dir:", dict(missing), file=sys.stderr)


if __name__ == "__main__":
    main()
