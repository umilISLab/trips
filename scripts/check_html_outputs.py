"""
Checks for the HTML pipeline outputs (legislatures XIII-XIX).

Run from the TRIPS directory with the project venv:

    python scripts/check_html_outputs.py fixtures   # targeted assertions on known sittings
    python scripts/check_html_outputs.py validate   # structural checks on every output
    python scripts/check_html_outputs.py linker     # name-linker accuracy, using XV-XIX idPersona as truth
    python scripts/check_html_outputs.py sparql --n 20   # compare with dati.camera.it ocd:intervento

Every check prints a summary; `fixtures` and `validate` exit non-zero on failure.
"""

import argparse
import glob
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bs4 import BeautifulSoup  # noqa: E402

from src.config import HTML_LEGISLATURES, OUTPUT_DIR  # noqa: E402
from src.html_fetch import iter_metas, read_raw  # noqa: E402
from src.html_link import load_or_build_roster  # noqa: E402
from src.sitting_names import file_id_from_dati_id, republic_file_id  # noqa: E402

PROCESSED = os.path.join(OUTPUT_DIR, "processed")
KEYS = ["speaker", "type", "content", "page_number_in_pdf", "speaker_uri", "speaker_group", "intervention_id", "source_url"]
TYPES = {"page-header", "section-header", "text", "note", "footnote", "table"}
P = "http://dati.camera.it/ocd/persona.rdf/p"


def output_path(seduta_id: str) -> str | None:
    """Processed file of a sitting given its dati.camera.it id (`s19_140` -> s190140_00-*.json)."""
    hits = glob.glob(os.path.join(PROCESSED, f"{file_id_from_dati_id(seduta_id)}_00-*.json"))
    return hits[0] if hits else None


def load(seduta_id: str) -> list[dict] | None:
    path = output_path(seduta_id)
    if path is None:
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def path_file_id(path: str) -> str:
    """`.../s190140_00-20230712.json` -> `s190140`."""
    return re.search(r"(s\d{6})_00-\d{8}\.json$", path).group(1)


def path_leg(path: str) -> int:
    return int(path_file_id(path)[1:3])


def html_outputs() -> list[str]:
    pattern = re.compile(r"s(\d{2})\d{4}_00-\d{8}\.json$")
    return sorted(
        p for p in glob.glob(os.path.join(PROCESSED, "s1[3-9]????_00-*.json"))
        if pattern.search(p) and int(pattern.search(p).group(1)) in HTML_LEGISLATURES
    )


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


class Checker:
    def __init__(self):
        self.failures, self.passed, self.skipped = [], 0, []

    def check(self, cond: bool, msg: str):
        if cond:
            self.passed += 1
        else:
            self.failures.append(msg)


def fixtures() -> int:
    c = Checker()

    def get(sid):
        items = load(sid)
        if items is None:
            c.skipped.append(sid)
        return items

    def speakers_of(items, label):
        return [i for i in items if i["type"] == "text" and i["speaker"] == label]

    # XIX: group, role, chair link, vote table, notes split from text.
    items = get("s19_140")
    if items:
        casu = speakers_of(items, "ANDREA CASU")
        c.check(casu and casu[0]["speaker_uri"] == [P + "308600"] and casu[0]["speaker_group"] == "PD-IDP",
                "s19_140: ANDREA CASU -> p308600, group PD-IDP")
        switch = next(k for k, i in enumerate(items) if i["content"].startswith("PRESIDENZA DEL VICEPRESIDENTE GIORGIO MULE"))
        before = {i["speaker_uri"][0] for i in speakers_of(items[:switch], "PRESIDENTE")}
        after = {i["speaker_uri"][0] for i in speakers_of(items[switch:], "PRESIDENTE")}
        c.check(before == {P + "307591"} and after == {P + "307130"},
                "s19_140: PRESIDENTE -> Fontana p307591, then Mulè p307130 after the presidency change")
        c.check(any(i["speaker"] == "ROBERTO GIACHETTI, SEGRETARIO" for i in items), "s19_140: role appended to label")
        c.check(any(i["type"] == "table" and "DDL 1183-A - VOTO FINALE" in i["content"] for i in items),
                "s19_140: vote summary table present")
        c.check(items[0]["content"] == "XIX LEGISLATURA" and items[0]["page_number_in_pdf"] == 1, "s19_140: title block first")
        c.check(casu and casu[0]["intervention_id"] == "sed0140.stenografico.tit00020.int00020", "s19_140: intervention_id")

    # XVII: three chairs in one sitting.
    items = get("s17_300")
    if items:
        chair_ids = {i["speaker_uri"][0] for i in speakers_of(items, "PRESIDENTE")}
        c.check(chair_ids == {P + "305892", P + "300480", P + "305757"},
                f"s17_300: chairs Di Maio, Giachetti, Boldrini (got {sorted(chair_ids)})")

    # XVI: <br/> paragraphs, page marker inside a paragraph, speaker change after <br/>, errata block.
    items = get("s16_300")
    if items:
        tremonti = speakers_of(items, "GIULIO TREMONTI, MINISTRO DELL'ECONOMIA E DELLE FINANZE")
        c.check(len(tremonti) > 20 and {i["page_number_in_pdf"] for i in tremonti} >= {51, 52},
                "s16_300: Tremonti's speech split into paragraphs across pages 51-52")
        c.check(any(i["speaker"] == "PRESIDENTE" and i["content"].startswith("Sono così esaurite le dichiarazioni")
                    and i["speaker_uri"] == [P + "23480"] for i in items),
                "s16_300: 'PRESIDENTE.' after <br/> inside Cicchitto's paragraph starts a new speech")
        c.check(any(i["type"] == "note" and i["content"].startswith("Testo sostituito con errata corrige") for i in items),
                "s16_300: errata corrige marker is a note")

    # XV: class-less progressivo paragraphs continue the speech; HTML date fixes the CSV.
    items = get("s15_100")
    if items:
        boato = speakers_of(items, "MARCO BOATO")
        c.check(len(boato) >= 20 and all(i["speaker_uri"] == [P + "20770"] for i in boato), "s15_100: MARCO BOATO -> p20770")
    c.check(output_path("s15_276") is not None and output_path("s15_276").endswith("-20080220.json"),
            "s15_276: date taken from the report (20080220), not the CSV (20082200)")

    # Sittings missing from dati.camera.it are still produced.
    c.check(output_path("s17_433") is not None, "s17_433 (not in SPARQL) processed")

    # XIV: unanchored secretary, group from the index, chair from spres.
    items = get("s14_461")
    if items:
        pistone = [i for i in items if i["speaker"].startswith("GABRIELLA PISTONE")]
        c.check(pistone and pistone[0]["speaker_uri"] == [P + "38250"] and pistone[0]["content"].startswith("legge il processo verbale"),
                "s14_461: unanchored 'GABRIELLA PISTONE, Segretario, legge...' -> p38250")
        c.check(all(i["speaker_uri"] == [P + "16050"] for i in speakers_of(items, "PRESIDENTE")),
                "s14_461: PRESIDENTE -> Mastella p16050 (VP in the chair)")
        desimone = speakers_of(items, "TITTI DE SIMONE")
        c.check(desimone and desimone[0]["speaker_group"] == "RC", "s14_461: group RC from the index")
        c.check(any(i["type"] == "note" and i["content"].startswith("(È approvato)") for i in items), "s14_461: note after <BR>")

    # XIII: provisional chair La Russa, unclosed anchors, legislature-wide pages renumbered.
    items = get("s13_001")
    if items:
        chair = {i["speaker_uri"][0] for i in speakers_of(items, "PRESIDENTE")}
        c.check(chair == {P + "22190", P + "33410"}, f"s13_001: chairs Violante and La Russa (got {sorted(chair)})")
        c.check(any(i["speaker"] == "ELENA MONTECCHI, SEGRETARIO" and i["speaker_uri"] == [P + "25160"] for i in items),
                "s13_001: unanchored secretary Montecchi -> p25160")
        c.check(any(i["type"] == "note" and i["content"].startswith("(Si leva in piedi") for i in items),
                "s13_001: '(<I>Si leva in piedi...</I>)' is a note")
    items = get("s13_065")
    if items:
        c.check(items[0]["page_number_in_pdf"] == 1 and max(i["page_number_in_pdf"] for i in items) < 100,
                "s13_065: printed pages 3813ff renumbered from 1")
    items = get("s13_440")
    if items:
        cherchi = speakers_of(items, "SALVATORE CHERCHI, RELATORE PER LA MAGGIORANZA")
        c.check(cherchi and cherchi[0]["speaker_uri"] == [P + "50291"] and cherchi[0]["content"].startswith("Il parere è contrario"),
                "s13_440: XIII unclosed anchor + italic role -> Cherchi p50291")
        c.check(sum(i["type"] == "table" for i in items) >= 10, "s13_440: v000.htm vote tables included")

    # Chair named only in spres.htm with the 1997 markup ("<B><BR>NAME</CENTER></B>").
    items = get("s13_248")
    if items:
        first_chair = next(i for i in items if i["type"] == "text" and i["speaker"] == "PRESIDENTE")
        c.check(first_chair["speaker_uri"] == [P + "34950"], "s13_248: first chair Acquarone p34950 from spres.htm")
    # Initials in a name and a stage direction inside the italic role.
    items = get("s13_414")
    if items:
        king = [i for i in items if i["speaker"].startswith("S.M. JUAN CARLOS I")]
        c.check(king and king[0]["speaker"] == "S.M. JUAN CARLOS I, RE DI SPAGNA", "s13_414: 'S.M. JUAN CARLOS I, Re di Spagna'")
    # Placeholder links "idPersona=xxx": text wrongly linked, chair typo, real name.
    items = get("s17_890")
    if items:
        c.check(any(i["speaker"] == "LAURA GARAVINI" and i["content"].startswith("L'IDLO, ad esempio") for i in items),
                "s17_890: '<a>L'IDLO</a>, ad esempio' continues Garavini's speech")
    items = get("s18_438")
    if items:
        c.check(any(i["speaker"] == "PRESIDENTE" and i["speaker_uri"] != ["none"]
                    and i["content"].startswith("Ha chiesto di parlare l'onorevole Trizzino") for i in items),
                "s18_438: 'PRESIDENE' typo -> chair")
    items = get("s17_784")
    if items:
        c.check(all(i["speaker_uri"] == [P + "306167"] for i in speakers_of(items, "GIAMPAOLO GALLI")),
                "s17_784: placeholder link resolved by the roster -> Galli p306167")

    # Drafts are not processed by default.
    for m in iter_metas([19]):
        if m.get("status") == "draft":
            c.check(output_path(m["seduta_id"]) is None, f"{m['seduta_id']}: draft not processed")

    print(f"fixtures: {c.passed} passed, {len(c.failures)} failed, skipped (not processed): {c.skipped}")
    for f in c.failures:
        print("  FAIL", f)
    return 1 if c.failures else 0


# --------------------------------------------------------------------------- #
# Corpus validator
# --------------------------------------------------------------------------- #

LEFTOVER = re.compile(r"<[a-zA-Z/][^>]*>|&[a-zA-Z]+;|&#\d+;|Vai alla scheda|\bPag\. \d+$|Ã.|â€")


def _source_letters(meta: dict) -> int:
    """Letters of the visible report text, without navigation and page markers."""
    leg, num = meta["leg"], meta["num"]
    if meta["family"] == "A":
        soup = BeautifulSoup(read_raw(leg, num, "stenografico.htm").decode("utf-8-sig", "replace"), "lxml")
        root = soup.find("div", id="wrapper") or soup.body
        for el in root.select("#navigator, span.numeroPagina"):
            el.decompose()
        text = root.get_text(" ")
    else:
        text = []
        for name in meta["sections"] + (["v000.htm"] if "v000.htm" in meta["files"] and meta["files"]["v000.htm"].get("status") == 200 else []):
            if meta["files"].get(name, {}).get("status") != 200:
                continue
            soup = BeautifulSoup(read_raw(leg, num, name).decode("cp1252", "replace"), "lxml")
            for t in soup.find_all("table"):
                if t.find("img", alt=re.compile(r"^(Back|Index|Forward)$", re.I)):
                    t.decompose()
            for h in soup.find_all(["h3", "h5"]):
                h.decompose()
            for el in soup.find_all(["center", "b"]):
                if re.match(r"\s*Resoconto stenografico dell'Assemblea\s*$", el.get_text()):
                    el.decompose()
            if name == "v000.htm":
                text.append(" ".join(t.get_text(" ") for t in soup.find_all("table")))
            else:
                text.append(soup.get_text(" "))
        text = " ".join(text)
    return sum(ch.isalpha() for ch in text)


def validate(sample: int) -> int:
    paths = html_outputs()
    metas = {republic_file_id(m["leg"], m["num"]): m for m in iter_metas(HTML_LEGISLATURES)}
    problems = defaultdict(list)
    ratios = {}
    rng = random.Random(0)
    retention_sample = set(rng.sample(paths, min(sample, len(paths)))) if sample else set(paths)
    for path in paths:
        sid = path_file_id(path)
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        if not items:
            problems["empty"].append(sid)
            continue
        last_page = 0
        for i, it in enumerate(items):
            if list(it.keys()) != KEYS:
                problems["keys"].append(f"{sid}#{i}")
            if it["type"] not in TYPES:
                problems["type"].append(f"{sid}#{i}")
            if not isinstance(it["page_number_in_pdf"], int) or it["page_number_in_pdf"] < 1:
                problems["page<1"].append(f"{sid}#{i}")
            elif it["page_number_in_pdf"] < last_page:
                problems["page_decreases"].append(f"{sid}#{i}")
            last_page = max(last_page, it["page_number_in_pdf"]) if isinstance(it["page_number_in_pdf"], int) else last_page
            if not it["content"].strip():
                problems["empty_content"].append(f"{sid}#{i}")
            if it["type"] != "table" and LEFTOVER.search(it["content"]):
                problems["leftover_markup"].append(f"{sid}#{i}: {LEFTOVER.search(it['content']).group(0)!r}")
            if it["type"] == "text" and re.search(r"\((Applausi|Commenti|Proteste)[^)]*\)", it["content"]):
                problems["note_inside_text"].append(f"{sid}#{i}")
            if it["speaker"] == "none" and it["speaker_uri"] != ["none"]:
                problems["uri_without_speaker"].append(f"{sid}#{i}")
            if it["type"] != "text" and it["speaker"] != "none":
                problems["speaker_on_non_text"].append(f"{sid}#{i}")
        if path in retention_sample and sid in metas:
            # speaker names and roles moved from the text into `speaker` count once per speech
            out_letters = sum(ch.isalpha() for it in items for ch in it["content"])
            prev = None
            for it in items:
                if it["type"] == "text" and it["speaker"] != "none":
                    key = (it["speaker"], it["intervention_id"])
                    if key != prev:
                        out_letters += sum(ch.isalpha() for ch in it["speaker"])
                    prev = key
            src = _source_letters(metas[sid])
            ratios[sid] = out_letters / max(1, src)

    print(f"validate: {len(paths)} outputs checked")
    severe = {"empty", "keys", "type", "page<1", "empty_content", "uri_without_speaker", "speaker_on_non_text"}
    for kind, hits in sorted(problems.items()):
        print(f"  {kind}: {len(hits)}  e.g. {hits[:5]}")
    if ratios:
        vals = sorted(ratios.values())
        low = sorted((v, k) for k, v in ratios.items() if v < 0.98)
        print(f"  text retention (letters out/in) over {len(vals)} sittings: min {vals[0]:.4f}, "
              f"median {vals[len(vals) // 2]:.4f}, max {vals[-1]:.4f}; below 0.98: {low[:10]}")
    bad = any(problems.get(k) for k in severe) or any(v < 0.97 for v in ratios.values())
    return 1 if bad else 0


# --------------------------------------------------------------------------- #
# Linker accuracy on family A (idPersona = ground truth)
# --------------------------------------------------------------------------- #


def linker(max_sittings: int) -> int:
    """
    Re-resolves family-A speakers by name with the family-B roster linker and
    compares against the idPersona links. Estimates the XIII-XIV linking accuracy.
    """
    paths = [p for p in html_outputs() if path_leg(p) >= 15]
    random.Random(0).shuffle(paths)
    paths = paths[:max_sittings]
    rosters = {}
    totals = Counter()
    errors = Counter()
    for path in paths:
        leg = path_leg(path)
        date = int(re.search(r"-(\d{8})\.json$", path).group(1))
        if leg not in rosters:
            rosters[leg] = load_or_build_roster(leg)
        roster = rosters[leg]
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        seen = set()
        for it in items:
            if it["type"] != "text" or it["speaker"] in ("none", "PRESIDENTE") or it["speaker_uri"] == ["none"]:
                continue
            truth = it["speaker_uri"][0]
            name, _, role = it["speaker"].partition(", ")
            key = (it["speaker"], truth)
            if key in seen:
                continue
            seen.add(key)
            uris, method = roster.resolve(name, role=role or None, date=date)
            totals["speakers"] += 1
            if not uris:
                totals["unresolved"] += 1
                errors[("unresolved", it["speaker"])] += 1
            elif uris == [truth]:
                totals["correct"] += 1
                totals[f"correct:{method}"] += 1
            else:
                totals["wrong"] += 1
                errors[("wrong", it["speaker"], truth, ",".join(uris), method)] += 1
    n = max(1, totals["speakers"])
    print(f"linker: {len(paths)} family-A sittings, {totals['speakers']} distinct (speaker, person) pairs")
    print(f"  correct {totals['correct'] / n:.4f}  wrong {totals['wrong'] / n:.4f}  unresolved {totals['unresolved'] / n:.4f}")
    print("  by method:", {k.split(':', 1)[1]: v for k, v in totals.items() if k.startswith("correct:")})
    for e, cnt in errors.most_common(15):
        print("   ", cnt, e)
    return 0


# --------------------------------------------------------------------------- #
# Cross-check with dati.camera.it ocd:intervento
# --------------------------------------------------------------------------- #


def sparql_check(n: int) -> int:
    from src.kb_retriever import KnowledgeBaseRetriever

    kb = KnowledgeBaseRetriever()
    dati_ids = {republic_file_id(m["leg"], m["num"]): m["seduta_id"] for m in iter_metas(HTML_LEGISLATURES)}
    paths = [p for p in html_outputs() if path_leg(p) >= 15]
    random.Random(1).shuffle(paths)
    totals = Counter()
    mismatches = []
    for path in paths[:n]:
        sid = dati_ids[path_file_id(path)]
        rows = kb.query(f"""
            SELECT ?rel ?dep WHERE {{
                ?d ocd:rif_seduta <http://dati.camera.it/ocd/seduta.rdf/{sid}> ; ocd:rif_intervento ?i .
                ?i dc:relation ?rel ; ocd:rif_deputato ?dep .
            }}""")
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        by_anchor = defaultdict(set)
        for it in items:
            if it["type"] == "text" and it["intervention_id"]:
                by_anchor[it["intervention_id"]].update(it["speaker_uri"])
        for r in rows:
            m = re.search(r"ancora=([^&#]+)", r["rel"])
            dm = re.search(r"/d(\d+)_\d+$", r["dep"])
            if not m or not dm:
                continue
            totals["sparql_interventions"] += 1
            anchor, truth = m.group(1), P + dm.group(1)
            if anchor not in by_anchor:
                totals["anchor_missing"] += 1
                mismatches.append((sid, anchor, "missing"))
            elif truth in by_anchor[anchor]:
                totals["agree"] += 1
            else:
                totals["disagree"] += 1
                mismatches.append((sid, anchor, truth, sorted(by_anchor[anchor])))
    print(f"sparql: {min(n, len(paths))} sittings, {totals['sparql_interventions']} SPARQL interventions with a deputy: "
          f"{totals['agree']} agree, {totals['disagree']} disagree, {totals['anchor_missing']} anchors not found")
    for m in mismatches[:15]:
        print("   ", m)
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("check", choices=["fixtures", "validate", "linker", "sparql"])
    parser.add_argument("--n", type=int, default=20, help="sittings for sparql/linker checks")
    parser.add_argument("--retention-sample", type=int, default=0,
                        help="validate: measure text retention on N random sittings (0 = all)")
    args = parser.parse_args()
    if args.check == "fixtures":
        sys.exit(fixtures())
    if args.check == "validate":
        sys.exit(validate(args.retention_sample))
    if args.check == "linker":
        sys.exit(linker(args.n))
    sys.exit(sparql_check(args.n))


if __name__ == "__main__":
    main()
