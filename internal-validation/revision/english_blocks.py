"""Find blocks the VLM rendered in English instead of transcribing (reviewer 3
audit). A block is flagged when it has >= 15 word tokens and English function
words make up >= 20% of them while Italian ones make up < 5%.
Writes english_blocks.tsv (one row per flagged block). Read-only on the data."""
import json, os, re, sys, csv, zipfile
from collections import Counter
from multiprocessing import Pool

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
import speeches_stats as ss  # noqa: E402

WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
EN = set("the of and to is that which this with for are was be by it not have has from as at "
         "an we they would will been their there these".split())
IT = set("il lo la gli le di che e è non per un una del della dei delle nel nella con si "
         "sono ha al alla da come anche più".split())


def flag(text):
    w = [x.lower() for x in WORD.findall(text or "")]
    if len(w) < 15:
        return None
    en = sum(x in EN for x in w) / len(w)
    it = sum(x in IT for x in w) / len(w)
    return (en, it) if en >= 0.20 and it < 0.05 else None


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
        name = os.path.basename(member)
    n_text = 0
    hits = []
    for i, b in enumerate(blocks):
        n_text += 1
        f = flag(b.get("content"))
        if f:
            hits.append((leg, name, i, b.get("page_number_in_pdf"), b.get("type"),
                         f"{f[0]:.2f}", (b.get("content") or "")[:120].replace("\t", " ")))
    return leg, n_text, hits


def main():
    legs = ss.load_legislatures()
    per_leg = Counter()
    per_leg_hits = Counter()
    out = os.path.join(os.path.dirname(__file__), "english_blocks.tsv")
    with open(out, "w", newline="", encoding="utf-8") as fh, \
            Pool(max(1, (os.cpu_count() or 2) - 2), initializer=ss._init, initargs=(legs,)) as pool:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["legislature", "file", "block", "page", "type", "en_share", "content"])
        for leg, n, hits in pool.imap_unordered(work, ss.tasks(), chunksize=16):
            per_leg[leg] += n
            per_leg_hits[leg] += len(hits)
            w.writerows(hits)
    for leg in ss.HIST_ORDER + ss.REP_ORDER:
        if per_leg[leg]:
            print(f"{leg}\t{per_leg_hits[leg]}\t{per_leg[leg]}\t{per_leg_hits[leg] / per_leg[leg]:.5f}")


if __name__ == "__main__":
    main()
