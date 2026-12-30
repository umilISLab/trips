"""Per-legislature profile for the Scientific Data revision (reviewer 3).

For every legislature (1848-2026) it reports, from the JSON layer:
  turns            consecutive speech blocks by the same speaker merged (the
                   unit the TEI encodes as one <u>; speech blocks only)
  speakers         distinct persons among uniquely attributed speech blocks
  kb_members       persons holding a Chamber mandate in that legislature in
                   the dati.camera register (camera_register.cache.json)
  party_share      share of `speakers` with a party in wikidata_matches.json
  unresolved split speech blocks with no URI, by cause:
                   unk   label not extracted (speaker == "unknown")
                   role  printed label is an office (PRESIDENTE, MINISTRO, ...)
                   name  printed name not linked to any candidate
It also counts TEI <u> per legislature, from ParlaMint-IT-CD.TEI (1848-1948)
and ParlaMint-IT-CD.TEI-rep (1948-2026).

Writes legislature_profile.tsv next to this script. Read-only on the data.
"""
import json, os, re, sys, glob, csv, zipfile
from collections import Counter, defaultdict
from multiprocessing import Pool

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
import speeches_stats as ss  # noqa: E402

ROLE = re.compile(r"\b(PRESIDENTE|MINISTRO|SOTTOSEGRETARIO|SEGRETARIO|QUESTORE|RELATORE|"
                  r"COMMISSARIO|SOTTO-SEGRETARIO|VICE-?PRESIDENTE|CAPO DEL GOVERNO)\b")


def norm_uris(b):
    u = b.get("speaker_uri")
    u = u if isinstance(u, list) else [u]
    return [x for x in u if x and x != "none"]


def profile(blocks):
    turns = 0
    prev = None
    spk = Counter()
    unres = Counter()
    for b in blocks:
        if b.get("type") != "text" or not (b.get("content") or "").strip():
            # notes/headers between speech blocks do not end a turn in TEI only if
            # classified as stage directions; we approximate: section headers end it
            if b.get("type") == "section-header":
                prev = None
            continue
        label = (b.get("speaker") or "").strip()
        if not label or label.lower() == "none":
            prev = None
            continue
        uris = norm_uris(b)
        if not uris and ss.is_anonymous(label):
            prev = None
            continue
        key = tuple(uris) if uris else ("L", label)
        if key != prev:
            turns += 1
        prev = key
        if len(uris) == 1:
            spk[uris[0]] += 1
        elif not uris:
            if label.lower() == "unknown":
                unres["unk"] += 1
            elif ROLE.search(label.upper()):
                unres["role"] += 1
            else:
                unres["name"] += 1
    return turns, spk, unres


def work(task):
    kind, ref = task
    if kind == "dir":
        sid = ss.dir_sid(ref)
        leg = ss._LEGS.get(sid) or ("regno_30" if sid.startswith("DC") else None)
        with open(os.path.join(ss.JSON_DIR, ref), encoding="utf-8") as fh:
            blocks = json.load(fh)
    else:
        zpath, member = ref.split("::", 1)
        leg = "repubblica_" + ss.ZIP_NAME.search(member).group("leg")
        if zpath not in ss._ZF:
            ss._ZF[zpath] = zipfile.ZipFile(zpath)
        with ss._ZF[zpath].open(member) as fh:
            blocks = json.load(fh)
    return leg, profile(blocks)


def tei_utterances():
    out = Counter()
    term = re.compile(r'#TERM\.([a-z_0-9]+)')
    # the merged 1848-2026 corpus once it is in place (a 2026/ folder), else the two old ones
    merged = os.path.join(ROOT, "ParlaMint-IT-CD.TEI")
    if os.path.isdir(os.path.join(merged, "2026")):
        files = glob.glob(os.path.join(merged, "[12]*", "*.xml"))
    else:
        files = glob.glob(os.path.join(merged, "1*", "*.xml"))
        files += glob.glob(os.path.join(ROOT, "ParlaMint-IT-CD.TEI-rep", "[12]*", "*.xml"))
    for f in files:
        with open(f, encoding="utf-8") as fh:
            txt = fh.read()
        m = term.search(txt)
        leg = m.group(1) if m else "?"
        if leg == "camera_fasci":
            leg = "regno_30"
        out[leg] += txt.count("<u ")
    return out


def main():
    legs = ss.load_legislatures()
    agg = defaultdict(lambda: {"turns": 0, "spk": Counter(), "unres": Counter()})
    with Pool(max(1, (os.cpu_count() or 2) - 2), initializer=ss._init, initargs=(legs,)) as pool:
        for leg, (t, s, u) in pool.imap_unordered(work, ss.tasks(), chunksize=16):
            a = agg[leg]
            a["turns"] += t
            a["spk"].update(s)
            a["unres"].update(u)

    reg = json.load(open(os.path.join(ROOT, "camera_register.cache.json")))
    # mandates the cached register lacks (legislature XIX, open-ended), from
    # register_supplement.json (convert/supplement.py), as the converter uses them
    sup_path = os.path.join(ROOT, "register_supplement.json")
    if os.path.exists(sup_path):
        for p, ms in json.load(open(sup_path))["mandates"].items():
            have = {(m["body"], m["leg"]) for m in reg["mandates"].get(p, ())}
            reg["mandates"].setdefault(p, []).extend(m for m in ms if (m["body"], m["leg"]) not in have)
    members = defaultdict(set)
    for p, ms in reg["mandates"].items():
        for m in ms:
            if m.get("body") == "camera" and m.get("leg"):
                members[m["leg"].rsplit("/", 1)[-1]].add(p)
    wm = json.load(open(os.path.join(ROOT, "wikidata_matches.json")))
    party = {r["camera_uri"] for r in wm if r.get("political_party")}
    tei_u = tei_utterances()

    rows = []
    for leg in ss.HIST_ORDER + ss.REP_ORDER:
        if leg not in agg:
            continue
        a = agg[leg]
        spk = set(a["spk"])
        rows.append({
            "legislature": leg,
            "turns_json": a["turns"],
            "u_tei": tei_u.get(leg, ""),
            "speakers": len(spk),
            "kb_members": len(members.get(leg, ())),
            "speakers_in_kb_members": len(spk & members.get(leg, set())),
            "party_share": f"{len(spk & party) / len(spk):.3f}" if spk else "",
            "unres_unknown_label": a["unres"]["unk"],
            "unres_role_label": a["unres"]["role"],
            "unres_name_label": a["unres"]["name"],
        })
    allspk = set().union(*(set(a["spk"]) for a in agg.values()))
    hist = set().union(*(set(a["spk"]) for l, a in agg.items() if not l.startswith("repubblica")))
    rep = set().union(*(set(a["spk"]) for l, a in agg.items() if l.startswith("repubblica")))
    tot = {"speakers_all": len(allspk), "speakers_1848_1948": len(hist), "speakers_1948_2026": len(rep),
           "party_share_all": round(len(allspk & party) / len(allspk), 4),
           "party_share_1848_1948": round(len(hist & party) / len(hist), 4),
           "party_share_1948_2026": round(len(rep & party) / len(rep), 4)}
    with open(os.path.join(os.path.dirname(__file__), "legislature_profile_totals.json"), "w") as fh:
        json.dump(tot, fh, indent=1)
    out = os.path.join(os.path.dirname(__file__), "legislature_profile.tsv")
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]), delimiter="\t")
        w.writeheader()
        w.writerows(rows)
    print("wrote", out, file=sys.stderr)


if __name__ == "__main__":
    main()
