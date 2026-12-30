"""Fill what the dati.camera register cache lacks, from Wikidata and the reports.

The dati.camera.it SPARQL endpoint is suspended for maintenance until January
2027, and the cached register (`camera_register.cache.json`) misses three
things:

* every record still running when it was harvested -- `camera._period` keeps
  only closed "YYYYMMDD-YYYYMMDD" periods -- hence legislature XIX itself, its
  Chamber mandates, and the Meloni cabinet with its offices;
* the dati.camera.it names of the persons first met in the Republican corpus,
  harvested after the endpoint went down: 1,198 of them have neither those nor
  a Wikidata family name, and fell back to the printed speaker label.

`python -m convert.supplement` builds `register_supplement.json` (read by the
converter, which only ever uses it where the register has nothing) and a
provenance table, `internal-validation/register-supplement.tsv`, with one row
per supplied value and its source:

  terms       repubblica_19 from 2022-10-13, open-ended;
  mandates    XIX Chamber mandates: Wikidata P39 = Q18558478 (member of the
              Chamber of Deputies) with P2937 = Q114381503 (XIX legislature),
              P580/P582 as dates, mapped to personas by wikidata_matches.json
              or P1341;
  governments the Meloni cabinet (Q114796219), open-ended;
  government  its ministers (P39 with P5054 = Q114796219). Wikidata records
              no undersecretaries for it;
  names       surname/forename for the persons whose persName is a <term>:
              from the Wikidata label (split at the surname printed in the
              report, or at P734), or for those without Wikidata from the
              printed label itself (MANUAL_NAMES, read off the label by hand).

Open-ended periods use the sentinel `OPEN` ("99991231"), which sorts after any
date and is never written: an affiliation or event ending OPEN has no @to.
"""
from __future__ import annotations

import csv
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from .common import OPEN

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "register_supplement.json")
PROVENANCE = os.path.join(ROOT, "internal-validation", "register-supplement.tsv")
WDQS = "https://query.wikidata.org/sparql"
UA = "corpus-metadata-check/0.1"

PERSONA = "http://dati.camera.it/ocd/persona.rdf/"
LEG19 = "http://dati.camera.it/ocd/legislatura.rdf/repubblica_19"
WD = "http://www.wikidata.org/entity/"
Q_DEPUTY = "Q18558478"
Q_LEG19 = "Q114381503"
Q_MELONI = "Q114796219"
MELONI_URI = WD + Q_MELONI
MELONI_FROM = "20221022"

# Persons with neither a dati.camera.it name nor a Wikidata item: the name as
# printed in the report (role and procedural words removed), read by hand.
# Those whose forename the report never gives stay a <term> with the surname.
MANUAL_NAMES = {
    "p200398": ("Fontana", "Alessandro"), "p300011": ("Barabaschi", "Sergio"),
    "p300028": ("Bianco", "Vito"), "p300039": ("Caleffi", "Franco"),
    "p300041": ("Caramazza", "Ignazio Francesco"), "p300050": ("Carzaniga", "Alberto"),
    "p300053": ("Chimenti", "Carlo"), "p300062": ("Colombo", "Umberto"),
    "p300073": ("Corradini", "Luciano"), "p300100": ("Frova", "Alessandro"),
    "p300106": ("Gardini", "Walter"), "p300108": ("Garilli", "Alessandro"),
    "p300111": ("Gerelli", "Emilio"), "p300115": ("Grassi", "Matelda"),
    "p300129": ("Liso", "Francesco"), "p300139": ("Mastrobuono", "Luigi"),
    "p300169": ("Porzio Serravalle", "Etheldedra"), "p300174": ("Ratti", "Giorgio"),
    "p300176": ("Ricciardi", "Edilberto"), "p300185": ("Rossi", "Luigi"),
    "p300189": ("Santoro", "Carlo Maria"),
    "p300196": ("Scammacca del Murgo e dell'Agone", "Emanuele"),
    "p300200": ("Silvestri", "Stefano"), "p300212": ("Vozzi", "Ernesto"),
    "p300221": ("Manzini", "Giovanni"), "p300601": ("Scotti", "Luigi"),
    "p300635": ("Tanzi", "Vito"), "p300636": ("Brambilla", "Alberto"),
    "p301071": ("Russo", "Ferdinando"), "p302301": ("Bianchi", "Alessandro"),
    "p302324": ("Forcieri", "Giovanni Lorenzo"), "p302347": ("Piatti", "Gianni"),
    "p306554": ("Giordani", "Simonetta"), "p309240": ("Sbarra", "Luigi"),
}
MANUAL_TERMS = {"p300681": "Vaccaro", "p300712": "Martinez", "p300967": "Spinelli"}
# Wikidata gives these three the family-name item whose label is the English
# "Brown"; they are named Bruno (as printed in the reports). Applied over Wikidata.
NAME_OVERRIDES = {"p29070": ("Bruno", "Paolo"), "p29060": ("Bruno", "Antonio"),
                  "p302282": ("Bruno", "Franco")}

_PARTICLES = {"de", "di", "del", "della", "dello", "dei", "degli", "delle", "da",
              "dal", "dalla", "dall'", "d'", "dell'", "lo", "la", "li", "le",
              "van", "von"}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").upper()


def _words(s: str) -> set[str]:
    return set(re.findall(r"[A-Z']+", _norm(s)))


def split_label(label: str, printed: str, family: str | None = None):
    """(forename, surname) from a Wikidata label such as 'Angela Giovagnoli
    Sposetti'. The surname starts at the last token if the report prints it;
    otherwise at the first non-initial token the report prints ('GIOVAGNOLI
    ANGELA' -> 'Giovagnoli Sposetti'); otherwise at P734 if the label contains
    it; otherwise at the last token. Particles before it join the surname."""
    label = re.sub(r"\s*\(.*\)$", "", label).strip()
    toks = label.split()
    if len(toks) < 2:
        return None, None
    printed_words = _words(printed)
    start = None
    if _norm(toks[-1]) in printed_words:
        start = len(toks) - 1
    else:
        for i in range(1, len(toks)):
            if _norm(toks[i]) in printed_words:
                start = i
                break
    if start is None and family:
        fam = family.split()
        for i in range(1, len(toks) - len(fam) + 1):
            if [_norm(t) for t in toks[i:i + len(fam)]] == [_norm(t) for t in fam]:
                start = i
                break
    if start is None:
        start = len(toks) - 1
    while start > 1 and toks[start - 1].lower() in _PARTICLES:
        start -= 1
    return " ".join(toks[:start]), " ".join(toks[start:])


def _sparql(query: str) -> list[dict]:
    data = urllib.parse.urlencode({"query": query}).encode()
    for wait in (5, 15, 30, 60, 120):
        req = urllib.request.Request(WDQS, data=data, headers={
            "Accept": "application/sparql-results+json", "User-Agent": UA,
            "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=180) as fh:
                return json.load(fh)["results"]["bindings"]
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                raise
            time.sleep(int(e.headers.get("Retry-After") or wait))
    raise RuntimeError("Wikidata query service kept refusing")


def _v(b, k):
    return b[k]["value"] if k in b else None


def _ymd(xsd):
    """'2022-10-13T00:00:00Z' -> '20221013'."""
    return xsd[:10].replace("-", "") if xsd else None


def _persona_of(wd_matches_path: str):
    by_qid: dict[str, list[str]] = {}
    with open(wd_matches_path, encoding="utf-8") as fh:
        for r in json.load(fh):
            q = (r.get("wikidata_uri") or "").rsplit("/", 1)[-1]
            if q:
                by_qid.setdefault(q, []).append(r["camera_uri"])

    def persona(b):
        q = b["p"]["value"].rsplit("/", 1)[-1]
        if q in by_qid and len(by_qid[q]) == 1:
            return by_qid[q][0]
        cam = _v(b, "cam")
        if cam:
            return PERSONA + ("pr" + cam[1:] if cam.startswith("r") else "p" + cam)
        return None
    return persona


# Wikidata attaches some Meloni ministers to the position items of earlier
# names of the same ministry; the offices take the names the ministries bear in
# this cabinet (D.L. 173/2022 renamed several of them).
MELONI_LABELS = {
    "Ministro degli esteri": "Ministro degli affari esteri e della cooperazione internazionale",
    "Ministro dello sviluppo economico": "Ministro delle imprese e del made in Italy",
    "Ministro dell'università e della ricerca scientifica e tecnologica": "Ministro dell'università e della ricerca",
    "Ministro dei beni e delle attività culturali": "Ministro della cultura",
    "Ministro del turismo e dello spettacolo": "Ministro del turismo",
    "Ministro per il turismo": "Ministro del turismo",
    # the register's own form of the two offices
    "Presidente del Consiglio dei ministri": "Presidente del Consiglio",
    "Vice Presidente del Consiglio dei ministri": "Vice Presidente del Consiglio",
}


def _office_label(wd_label: str) -> str | None:
    """'ministro della giustizia della Repubblica Italiana' -> 'Ministro della
    giustizia', in the register's own form; None for positions that are not
    government offices."""
    lab = re.sub(r"\s+della Repubblica Italiana$", "", wd_label.strip())
    low = lab.lower()
    if low.startswith("vicepresidente del consiglio"):
        return "Vice Presidente" + lab[len("vicepresidente"):]
    for head in ("ministro", "presidente del consiglio", "sottosegretario", "viceministro"):
        if low.startswith(head):
            return lab[0].upper() + lab[1:]
    return None


def term_persons(listperson_paths) -> dict[str, tuple[str | None, str]]:
    """{persona_uri: (qid, printed label)} of the persons whose persName is a <term>."""
    from lxml import etree
    ns = {"t": "http://www.tei-c.org/ns/1.0"}
    xid = "{http://www.w3.org/XML/1998/namespace}id"
    out = {}
    for path in listperson_paths:
        if not os.path.exists(path):
            continue
        for p in etree.parse(path).iterfind(".//t:person", ns):
            term = p.find("t:persName/t:term", ns)
            if term is None:
                continue
            q = [i.text.rsplit("/", 1)[-1] for i in p.iterfind("t:idno", ns)
                 if i.get("subtype") == "wikimedia"]
            out[PERSONA + p.get(xid)] = (q[0] if q else None, term.text or "")
    return out


def build(wd_matches_path=os.path.join(ROOT, "wikidata_matches.json"),
          listperson_paths=(os.path.join(ROOT, "ParlaMint-IT-CD.TEI", "ParlaMint-IT-CD-listPerson.xml"),
                            os.path.join(ROOT, "ParlaMint-IT-CD.TEI-rep", "ParlaMint-IT-CD-listPerson.xml")),
          out_path=OUT, provenance_path=PROVENANCE):
    persona = _persona_of(wd_matches_path)
    prov = []
    sup = {"terms": {LEG19: {"from": "20221013", "to": OPEN}},
           "mandates": {}, "governments": {}, "government": {}, "names": {}}
    prov.append(("term", LEG19, "from 20221013, open", "dati.camera.it XIX term start (TERM.repubblica_19)"))

    # XIX Chamber mandates
    rows = _sparql(f"""SELECT ?p ?start ?end ?cam WHERE {{
        ?p p:P39 ?st . ?st ps:P39 wd:{Q_DEPUTY} ; pq:P2937 wd:{Q_LEG19} .
        OPTIONAL {{ ?st pq:P580 ?start }} OPTIONAL {{ ?st pq:P582 ?end }}
        OPTIONAL {{ ?p wdt:P1341 ?cam }} }}""")
    unmapped = 0
    for b in rows:
        uri = persona(b)
        if not uri:
            unmapped += 1
            continue
        frm, to = _ymd(_v(b, "start")) or "20221013", _ymd(_v(b, "end")) or OPEN
        rec = {"body": "camera", "from": frm, "to": to, "leg": LEG19}
        if rec not in sup["mandates"].setdefault(uri, []):
            sup["mandates"][uri].append(rec)
            prov.append(("mandate", uri, f"{frm}-{'' if to == OPEN else to}", b["p"]["value"]))
    print(f"[supplement] XIX mandates: {len(sup['mandates'])} personas "
          f"({unmapped} Wikidata deputies without a persona)")

    # the Meloni cabinet and its offices
    sup["governments"][MELONI_URI] = {"label": "I Governo Meloni (22.10.2022 - )",
                                      "from": MELONI_FROM, "to": OPEN}
    prov.append(("government", MELONI_URI, f"{MELONI_FROM}-", "Wikidata Q114796219"))
    rows = _sparql(f"""SELECT ?p ?posLabel ?start ?end ?cam WHERE {{
        ?p p:P39 ?st . ?st ps:P39 ?pos ; pq:P5054 wd:{Q_MELONI} .
        OPTIONAL {{ ?st pq:P580 ?start }} OPTIONAL {{ ?st pq:P582 ?end }}
        OPTIONAL {{ ?p wdt:P1341 ?cam }}
        ?pos rdfs:label ?posLabel FILTER(LANG(?posLabel) = "it") }}""")
    n_off = 0
    for b in rows:
        uri, label = persona(b), _office_label(_v(b, "posLabel") or "")
        label = MELONI_LABELS.get(label, label)
        if not uri or not label:
            continue
        rec = {"from": _ymd(_v(b, "start")) or MELONI_FROM, "to": _ymd(_v(b, "end")) or OPEN,
               "role": None, "gov": MELONI_URI, "organ": None, "label": label}
        if rec not in sup["government"].setdefault(uri, []):
            sup["government"][uri].append(rec)
            n_off += 1
            prov.append(("office", uri, f"{label} {rec['from']}-{'' if rec['to'] == OPEN else rec['to']}",
                         b["p"]["value"]))
    print(f"[supplement] Meloni cabinet: {n_off} offices of {len(sup['government'])} personas")

    # names of the persons that would otherwise be a <term>
    terms = term_persons(listperson_paths)
    qids = sorted({q for q, _ in terms.values() if q})
    labels: dict[str, dict] = {}
    for i in range(0, len(qids), 150):
        vals = " ".join("wd:" + q for q in qids[i:i + 150])
        for b in _sparql(f"""SELECT ?i ?it ?en ?fam WHERE {{ VALUES ?i {{ {vals} }}
              OPTIONAL {{ ?i rdfs:label ?it FILTER(LANG(?it) = "it") }}
              OPTIONAL {{ ?i rdfs:label ?en FILTER(LANG(?en) = "en") }}
              OPTIONAL {{ ?i wdt:P734 ?f . ?f rdfs:label ?fam FILTER(LANG(?fam) IN ("it", "mul", "en")) }} }}"""):
            r = labels.setdefault(b["i"]["value"].rsplit("/", 1)[-1], {})
            for k in ("it", "en", "fam"):
                if k in b:
                    r.setdefault(k, b[k]["value"])
        time.sleep(2)
    n_wd = n_manual = 0
    for uri, (q, printed) in sorted(terms.items()):
        pid = uri.rsplit("/", 1)[-1]
        if q:
            r = labels.get(q, {})
            label = r.get("it") or r.get("en")
            if not label:
                continue
            fore, sur = split_label(label, printed, r.get("fam"))
            if fore and sur:
                sup["names"][uri] = {"surname": sur, "forename": fore}
                n_wd += 1
                confirmed = _norm(sur.split()[0]) in _words(printed) or _norm(sur.split()[-1]) in _words(printed)
                prov.append(("name", uri, f"{fore} | {sur}",
                             f"Wikidata label {q} '{label}'" + ("" if confirmed else
                             f" (printed label '{printed}' does not contain the surname)")))
        elif pid in MANUAL_NAMES:
            sur, fore = MANUAL_NAMES[pid]
            sup["names"][uri] = {"surname": sur, "forename": fore}
            n_manual += 1
            prov.append(("name", uri, f"{fore} | {sur}", f"printed label '{printed}'"))
        elif pid in MANUAL_TERMS:
            sup["names"][uri] = {"term": MANUAL_TERMS[pid]}
            prov.append(("name", uri, MANUAL_TERMS[pid], f"printed label '{printed}' (no forename)"))
    for pid, (sur, fore) in NAME_OVERRIDES.items():
        sup["names"][PERSONA + pid] = {"surname": sur, "forename": fore, "override": True}
        prov.append(("name", PERSONA + pid, f"{fore} | {sur}",
                     "printed label; Wikidata family name labelled 'Brown'"))
    print(f"[supplement] names: {n_wd} from Wikidata labels, {n_manual} from printed labels, "
          f"{len(terms) - n_wd - n_manual} left as a term")

    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(sup, fh, ensure_ascii=False, indent=1, sort_keys=True)
    with open(provenance_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["kind", "persona_or_uri", "value", "source"])
        w.writerows(prov)
    return sup


def load(path=OUT) -> dict | None:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def apply(register: dict | None, camera_names: dict, sup: dict | None):
    """Merge the supplement into the loaded register and names, only where
    they have nothing: a term or cabinet the register knows, a persona with a
    mandate in the same term, an office in the same cabinet, a name the
    register gives -- all win over the supplement."""
    if not sup or register is None:
        return
    added = {"terms": 0, "mandates": 0, "governments": 0, "government": 0, "names": 0}
    for uri, rec in sup["terms"].items():
        if uri not in register["terms"]:
            register["terms"][uri] = rec
            added["terms"] += 1
    for uri, rec in sup["governments"].items():
        if uri not in register["governments"]:
            register["governments"][uri] = rec
            added["governments"] += 1
    for uri, recs in sup["mandates"].items():
        have = {(m["body"], m["leg"]) for m in register["mandates"].get(uri, ())}
        for m in recs:
            if (m["body"], m["leg"]) not in have:
                register["mandates"].setdefault(uri, []).append(m)
                added["mandates"] += 1
    for uri, recs in sup["government"].items():
        have = {g["gov"] for g in register["government"].get(uri, ())}
        for g in recs:
            if g["gov"] not in have:
                register["government"].setdefault(uri, []).append(g)
                added["government"] += 1
    for uri, rec in sup["names"].items():
        if rec.get("override") or not (camera_names.get(uri) or {}).get("cognome"):
            camera_names[uri] = {"supplement": rec}
            added["names"] += 1
    print("[supplement] applied: " + ", ".join(f"{v} {k}" for k, v in added.items()))


if __name__ == "__main__":
    build()
