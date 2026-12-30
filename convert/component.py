"""Convert one session JSON (a flat list of blocks) into one ParlaMint TEI component."""
from __future__ import annotations

from collections import Counter

from lxml import etree

from .common import (E, XML_ID, TEI_NS, EDITION,
                     term_info, term_number, term_short, body_name, main_title,
                     person_id_from_uri, is_chair, iso_date, dotted_date,
                     word_count, format_quantity, seat_city, subcorpus_id,
                     serialize)
from .metadata import read_blocks
from .language import lang, TAGGED

XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
from .nonspeech import extract, classify_note
from .respeaker import apply_corrections

PUBLISH_DATE = "2026-06-09"
# CC BY-SA 4.0, as the deposit: the register data come from dati.camera.it,
# whose licence is CC BY-SA 4.0 (ShareAlike). The ParlaMint 5.0 schema fixes
# <licence> to CC BY 4.0, so the corpus is validated against a copy of the
# schema that differs only in that value (convert/make-schema-ccbysa.sh).
LICENCE = "http://creativecommons.org/licenses/by-sa/4.0/"
DATASET_DOI = "https://doi.org/10.13130/RD_UNIMI/ATUOFC"

# Authors of the dataset, as in its citation, with their ORCID iDs.
AUTHORS = [
    ("Luigi Curini", "https://orcid.org/0000-0003-1974-9815"),
    ("Alfio Ferrara", "https://orcid.org/0000-0002-4991-4984"),
    ("Giovanni Pagano", "https://orcid.org/0000-0002-7825-3003"),
    ("Sergio Picascia", "https://orcid.org/0000-0001-6863-0082"),
]
CONVERTER = AUTHORS[3]


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

def resp_stmts():
    """The authors (project and method) and the conversion, as ParlaMint-IT
    lists its team: one <respStmt> per role, ORCID iDs in persName/@ref."""
    team = E("respStmt")
    for name, orcid in AUTHORS:
        team.append(E("persName", name, ref=orcid))
    team.append(E("resp", "Definizione del progetto e metodologia", xml_lang="it"))
    team.append(E("resp", "Project set-up and methodology", xml_lang="en"))
    conv = E("respStmt", E("persName", CONVERTER[0], ref=CONVERTER[1]))
    conv.append(E("resp", "Trascrizione automatica, identificazione degli oratori e "
                  "conversione in ParlaMint TEI", xml_lang="it"))
    conv.append(E("resp", "Automatic transcription, speaker identification and "
                  "conversion to ParlaMint TEI", xml_lang="en"))
    return [team, conv]


def funder():
    """The computing resources acknowledged in the Data Descriptor."""
    return E("funder",
             E("orgName", "Università degli Studi di Milano, INDACO Core facility "
               "per il calcolo ad alte prestazioni", xml_lang="it"),
             E("orgName", "Università degli Studi di Milano, INDACO Core facility "
               "for High Performance Computing", xml_lang="en"),
             E("ref", "www.unimi.it", target="http://www.unimi.it"))


def _common_publication():
    pub = E("publicationStmt")
    publisher = E("publisher")
    publisher.append(E("orgName", "Università degli Studi di Milano", xml_lang="it"))
    publisher.append(E("orgName", "University of Milan", xml_lang="en"))
    publisher.append(E("ref", "UNIMI Dataverse", target="https://dataverse.unimi.it/"))
    pub.append(publisher)
    # a DOI is a handle, hence subtype="handle"
    pub.append(E("idno", DATASET_DOI, type="URI", subtype="handle"))
    avail = E("availability", status="free")
    avail.append(E("licence", LICENCE))
    avail.append(E("p", "Quest'opera è rilasciata con ",
                   E("ref", "licenza Creative Commons Attribuzione - Condividi allo "
                     "stesso modo 4.0 Internazionale", target=LICENCE), " .", xml_lang="it"))
    avail.append(E("p", "This work is licensed under the ",
                   E("ref", "Creative Commons Attribution-ShareAlike 4.0 International "
                     "License", target=LICENCE), " .", xml_lang="en"))
    pub.append(avail)
    pub.append(E("date", PUBLISH_DATE, when=PUBLISH_DATE))
    return pub


# What `projectDesc` says the corpus contains. The 1848-1948 wording is the
# default and must stay byte-identical; `python -m convert --republic` switches
# it (via `set_scope`) for the Republican part.
SCOPE_HISTORICAL = ("from 1848 to 1948: the Chamber of Deputies of the "
                    "Kingdom of Sardinia and of the Kingdom of Italy, the Chamber of "
                    "Fasces and Corporations, the National Council and the "
                    "Constituent Assembly.")
SCOPE_REPUBLIC = ("from 1948 to 2026: the Chamber of Deputies of the Italian "
                  "Republic, legislatures I to XIX.")
SCOPE_ALL = ("from 1848 to 2026: the Chamber of Deputies of the Kingdom of "
             "Sardinia and of the Kingdom of Italy, the Chamber of Fasces and "
             "Corporations, the National Council, the Constituent Assembly and the "
             "Chamber of Deputies of the Italian Republic, legislatures I to XIX.")
_SCOPE = {"text": SCOPE_HISTORICAL}


def set_scope(text: str) -> None:
    _SCOPE["text"] = text


def parlamint_subcorpus(yyyymmdd: str) -> str:
    """Category of the ParlaMint-wide subcorpus taxonomy for a sitting date:
    #reference until 2020-01-30, #covid from 2020-01-31, and #covid #war from
    2022-02-24 (the combination the ParlaMint-IT sample uses)."""
    d = str(yyyymmdd)
    if d < "20200131":
        return "#reference"
    if d < "20220224":
        return "#covid"
    return "#covid #war"


def _project_desc():
    pd = E("projectDesc")
    pd.append(E("p",
                "This corpus was encoded following the ",
                E("ref", "ParlaMint encoding guidelines",
                  target="https://clarin-eric.github.io/ParlaMint/"),
                ". It contains the proceedings of the lower house of the Italian "
                "parliament " + _SCOPE["text"],
                xml_lang="en"))
    return pd


def _tag_usage(counts):
    td = E("tagsDecl")
    ns = E("namespace", name="http://www.tei-c.org/ns/1.0")
    for gi in sorted(counts):
        ns.append(E("tagUsage", gi=gi, occurs=str(counts[gi])))
    td.append(ns)
    return td


def _build_header(sitting, term, sitting_no, n_speeches, n_words, tag_counts):
    term_id, chamber_ana, _cat, term_it, term_en = term
    date_iso = iso_date(sitting.date)
    date_dot = dotted_date(sitting.date)
    body_it, body_en = body_name(sitting.legislatura_uri)
    short = term_short(sitting.legislatura_uri)
    tnum = term_number(sitting.legislatura_uri)

    header = E("teiHeader")
    fileDesc = E("fileDesc")
    # titleStmt
    ts = E("titleStmt")
    ts.append(E("title", main_title("it", term_it, f"Seduta {sitting_no}", date_iso),
                type="main", xml_lang="it"))
    ts.append(E("title", main_title("en", term_en, f"Sitting {sitting_no}", date_iso),
                type="main", xml_lang="en"))
    # The sub-title is the label every ParlaMint down-conversion shows for the
    # sitting (mk:title in parlamint-lib.xsl -> the Title column of *-meta.tsv);
    # unlike the regex-constrained main title it is free text, so it is where the
    # assembly is actually named.
    sub_it = [body_it] + ([short[0]] if short else []) + \
             [f"seduta {sitting_no}", date_dot]
    sub_en = [body_en] + ([short[1]] if short else []) + \
             [f"sitting {sitting_no}", date_dot]
    ts.append(E("title", ", ".join(sub_it), type="sub", xml_lang="it"))
    ts.append(E("title", ", ".join(sub_en), type="sub", xml_lang="en"))
    ts.append(E("meeting", body_it, ana=chamber_ana, corresp="#CD"))
    ts.append(E("meeting", term_it, corresp="#CD",
                ana=f"{chamber_ana} #parla.term #{term_id}", n=tnum))
    ts.append(E("meeting", f"Seduta {sitting_no}", corresp="#CD",
                ana=f"{chamber_ana} #parla.sitting", n=str(sitting_no)))
    ts.extend(resp_stmts())
    ts.append(funder())
    fileDesc.append(ts)
    fileDesc.append(E("editionStmt", E("edition", EDITION)))
    # extent
    ext = E("extent")
    ext.append(E("measure", f"{format_quantity(n_speeches, 'it')} discorsi",
                 unit="speeches", quantity=str(n_speeches), xml_lang="it"))
    ext.append(E("measure", f"{format_quantity(n_speeches, 'en')} speeches",
                 unit="speeches", quantity=str(n_speeches), xml_lang="en"))
    ext.append(E("measure", f"{format_quantity(n_words, 'it')} parole",
                 unit="words", quantity=str(n_words), xml_lang="it"))
    ext.append(E("measure", f"{format_quantity(n_words, 'en')} words",
                 unit="words", quantity=str(n_words), xml_lang="en"))
    fileDesc.append(ext)
    fileDesc.append(_common_publication())
    # sourceDesc
    sd = E("sourceDesc")
    bibl = E("bibl")
    bibl.append(E("title", f"{body_it}. Resoconti stenografici delle sedute",
                  type="main", xml_lang="it"))
    bibl.append(E("title", f"{body_en}. Stenographic reports of the sittings",
                  type="main", xml_lang="en"))
    bibl.append(E("idno", sitting.url or sitting.seduta_uri,
                  type="URI", subtype="parliament"))
    # HTML-derived Republican sittings (XIII-XIX): every report page the
    # blocks were extracted from.
    for u in getattr(sitting, "source_urls", None) or ():
        if u != sitting.url:
            bibl.append(E("idno", u, type="URI", subtype="parliament"))
    bibl.append(E("date", date_dot, when=date_iso))
    sd.append(bibl)
    fileDesc.append(sd)
    header.append(fileDesc)

    # encodingDesc (projectDesc + tagsDecl, per the component schema)
    enc = E("encodingDesc")
    enc.append(_project_desc())
    enc.append(_tag_usage(tag_counts))
    header.append(enc)

    # profileDesc
    prof = E("profileDesc")
    setdesc = E("settingDesc")
    setting = E("setting")
    setting.append(E("name", seat_city(sitting.date), type="city"))
    setting.append(E("name", "Italia", type="country", key="IT"))
    setting.append(E("date", date_dot, when=date_iso, ana="#parla.sitting"))
    setdesc.append(setting)
    prof.append(setdesc)
    header.append(prof)

    # revisionDesc
    rev = E("revisionDesc")
    rev.append(E("change", E("name", "Sergio Picascia"), ": Created from JSON.",
                 when=PUBLISH_DATE))
    header.append(rev)
    return header


# ---------------------------------------------------------------------------
# Body
# ---------------------------------------------------------------------------

class _Counters:
    def __init__(self):
        self.u = self.seg = self.note = self.head = self.pb = self.gap = 0
        self.vocal = self.kinesic = self.incident = 0


def _speaker_target(block):
    """Return (who, ambiguous, candidate_ids).

    who is '#pid' for a single resolved speaker, and None when the speaker is
    ambiguous or unidentified -- ParlaMint omits @who in that case rather than
    pointing every such utterance at one shared 'unknown' person.
    candidate_ids is the list of person ids for ambiguous cases.
    """
    uris = [u for u in (block.get("speaker_uri") or []) if u and u != "none"]
    if len(uris) == 1:
        return f"#{person_id_from_uri(uris[0])}", False, []
    if len(uris) > 1:
        return None, True, [person_id_from_uri(u) for u in uris]
    return None, False, []


def convert_component(json_path, sitting, sitting_no, cid, page_breaks=False,
                      corrections=None):
    """Build the TEI element for one session. Returns (tei_element, n_speeches, n_words)."""
    blocks = read_blocks(json_path)
    # PLAN 1.2 C: reattribute blocks whose printed surname names someone else
    apply_corrections(blocks, int(sitting.date[:4]), corrections or {})

    term = term_info(sitting.legislatura_uri)
    c = _Counters()
    n_words = 0

    # Build a list of "div plans": {head, children, has_u}. A new plan starts at
    # every section-header. At emit time the plan becomes a debateSection if it
    # holds at least one <u>, otherwise a commentSection.
    plans = []
    cur = {"head": None, "children": [], "has_u": False}
    plans.append(cur)
    open_u = None
    open_sig = None
    cur_page = None

    def new_id(kind, idx):
        return f"{cid}.{kind}{idx}"

    def stage_element(element, subtype, desc, raw):
        """Build the TEI element for an extracted stage direction."""
        if element == "note":
            c.note += 1
            return E("note", raw, xml_id=new_id("note", c.note))
        idx = getattr(c, element) + 1
        setattr(c, element, idx)
        el = E(element, xml_id=new_id(element, idx))
        if subtype:
            el.set("type", subtype)
        el.append(E("desc", desc, xml_lang="it"))
        return el

    def add_stage(el):
        """Stage directions attach to the running utterance when one is open."""
        if open_u is not None:
            open_u.append(el)
        else:
            add_child(el)

    def start_div(head_el=None):
        nonlocal cur, open_u, open_sig
        open_u = None
        open_sig = None
        cur = {"head": head_el, "children": [], "has_u": False}
        plans.append(cur)

    def add_child(el):
        cur["children"].append(el)

    def close_u():
        nonlocal open_u, open_sig
        open_u = None
        open_sig = None

    def maybe_pb(block):
        nonlocal cur_page
        # HTML-derived sittings have no pages to break on.
        if not page_breaks or getattr(sitting, "source_urls", None):
            return
        pg = block.get("page_number_in_pdf")
        if pg is not None and pg != cur_page:
            cur_page = pg
            c.pb += 1
            pb = E("pb", n=str(pg))
            if sitting.url:
                pb.set("source", sitting.url)
            if open_u is not None:
                open_u.append(pb)
            else:
                add_child(pb)

    for block in blocks:
        btype = block.get("type")
        content = (block.get("content") or "").strip()
        label = block.get("speaker") or ""
        # The source marks an attributed-but-unnamed speaker with the literal
        # string "unknown". That still makes the block an utterance, but there is
        # no printed label to reproduce in a <note type="speaker">.
        has_speaker = label not in ("", "none")
        has_label = has_speaker and label != "unknown"

        if btype == "page-header":
            continue  # page furniture, dropped

        if btype == "section-header":
            if content:
                c.head += 1
                start_div(E("head", content, xml_id=new_id("head", c.head)))
            else:
                close_u()
            continue

        if btype in ("note", "stage-direction", "footnote", "table"):
            # A plain note whose content is a fully parenthesized stage
            # direction / editorial formula (either extracted from speech by
            # nonspeech.py or block-level in the source) becomes
            # vocal/kinesic/incident/note WITHOUT closing the utterance:
            # the same speaker continues around it.
            if btype in ("note", "stage-direction") and content:
                target = classify_note(content)
                if target is not None:
                    element, subtype, desc = target
                    add_stage(stage_element(element, subtype, desc, content))
                    maybe_pb(block)
                    continue
            close_u()
            if content:
                c.note += 1
                ntype = {"footnote": "footnote", "table": "table"}.get(btype)
                attrs = {"xml_id": new_id("note", c.note)}
                if ntype:
                    attrs["type"] = ntype
                add_child(E("note", content, **attrs))
            continue

        # btype == "text"
        if not content:
            continue

        who, ambiguous, candidates = _speaker_target(block)
        is_utterance = bool([u for u in (block.get("speaker_uri") or [])
                             if u and u != "none"]) or has_speaker

        if not is_utterance:
            # narrative without a speaker; fully parenthesized stage
            # directions attach to the running utterance instead
            target = classify_note(content)
            if target is not None:
                element, subtype, desc = target
                add_stage(stage_element(element, subtype, desc, content))
            else:
                close_u()
                c.note += 1
                add_child(E("note", content, xml_id=new_id("note", c.note)))
            maybe_pb(block)
            continue

        # Consecutive blocks merge into one <u> only if they are the same speaker.
        # With a resolved @who the URI settles that, and label variants ("VILLA"
        # vs "VILLA, ministro") should still merge. Without one, the printed label
        # is the only evidence we have, so it has to be part of the key -- else
        # two different unnamed speakers collapse into a single utterance and the
        # second one's speaker note is dropped.
        sig = (who, tuple(candidates), label if who is None else None)
        if open_u is None or sig != open_sig:
            close_u()
            # speaker label note (mirrors ParlaMint convention)
            if has_label:
                c.note += 1
                add_child(E("note", label, type="speaker",
                           xml_id=new_id("note", c.note)))
            if ambiguous and candidates:
                c.note += 1
                cand_refs = " ".join(f"#{cid_}" for cid_ in candidates)
                add_child(E("note",
                           f"Attribuzione ambigua; candidati: {cand_refs}",
                           type="speaker", xml_id=new_id("note", c.note)))
            c.u += 1
            ana = "#chair" if is_chair(label) else "#regular"
            open_u = E("u", ana=ana, who=who, xml_id=new_id("u", c.u))
            add_child(open_u)
            cur["has_u"] = True
            open_sig = sig
        maybe_pb(block)
        # Safety net for JSON that has not been through `python -m convert.nonspeech`:
        # split off any stage-direction parentheticals still inline in the text.
        for part in extract(content):
            if part[0] == "text":
                c.seg += 1
                open_u.append(E("seg", part[1], xml_id=new_id("seg", c.seg)))
                n_words += word_count(part[1])
            else:
                _, element, subtype, desc, raw = part
                open_u.append(stage_element(element, subtype, desc, raw))

    # Assemble the body from the div plans.
    body = E("body")
    for plan in plans:
        if plan["head"] is None and not plan["children"]:
            continue
        if plan["has_u"]:
            d = E("div", type="debateSection")
            if plan["head"] is not None:
                d.append(plan["head"])
            for ch in plan["children"]:
                d.append(ch)
        else:
            # commentSection requires at least one comment/pb.
            d = E("div", type="commentSection")
            if plan["children"]:
                if plan["head"] is not None:
                    d.append(plan["head"])
                for ch in plan["children"]:
                    d.append(ch)
            else:
                # lone head -> demote to a note so the section is non-empty
                c.note += 1
                d.append(E("note", plan["head"].text or "",
                           xml_id=new_id("note", c.note)))
        body.append(d)

    if len(body) == 0:
        c.note += 1
        empty = E("div", type="commentSection")
        empty.append(E("note", "(Nessun contenuto testuale.)",
                       xml_id=new_id("note", c.note)))
        body.append(empty)

    n_speeches = c.u
    # The shared subcorpus taxonomy (#reference / #covid / #war, by date; the
    # 1848-1948 part is wholly #reference), plus our own assembly category.
    sub = (f"{parlamint_subcorpus(sitting.date)} "
           f"#{subcorpus_id(sitting.legislatura_uri)}")
    text = E("text", ana=sub, xml_lang="it")
    text.append(body)

    # @xml:lang on the elements whose own text is not Italian (convert/language.py);
    # the printed speaker designations are names, not text in a language
    for el in text.iter(f"{{{TEI_NS}}}seg", f"{{{TEI_NS}}}note", f"{{{TEI_NS}}}head"):
        if el.get("type") == "speaker":
            continue
        lg = lang(" ".join(el.itertext()))
        if lg in TAGGED:
            el.set(XML_LANG, lg)

    # tagUsage from the actual content elements
    tag_counts = Counter()
    for el in text.iter():
        if isinstance(el.tag, str):
            tag_counts[etree.QName(el).localname] += 1

    header = _build_header(sitting, term, sitting_no, n_speeches, n_words,
                           dict(tag_counts))

    tei = E("TEI", ana=f"#parla.sitting {sub}", xml_lang="it",
            nsmap={None: TEI_NS})
    tei.set(XML_ID, cid)
    tei.append(header)
    tei.append(text)
    return tei, n_speeches, n_words


def write_component(tei, out_path):
    serialize(tei, out_path)
