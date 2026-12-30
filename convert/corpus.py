"""Build the ParlaMint-IT-CD.xml teiCorpus root file."""
from __future__ import annotations

from .common import (E, XML_ID, TEI_NS, XI_NS, CORPUS_PREFIX, EDITION,
                     term_info, term_number, body_name, main_title,
                     iso_date, dotted_date, format_quantity, seat_cities,
                     xinclude, serialize)
from .component import (_common_publication, _project_desc, PUBLISH_DATE,
                        resp_stmts, funder)

TAXONOMIES = [
    "ParlaMint-taxonomy-parla.legislature.xml",
    "ParlaMint-taxonomy-speaker_types.xml",
    "ParlaMint-taxonomy-subcorpus.xml",
    "ParlaMint-IT-CD-taxonomy-assembly.xml",
]


def _tag_usage(counts: dict[str, int]):
    td = E("tagsDecl")
    ns = E("namespace", name="http://www.tei-c.org/ns/1.0")
    for gi in sorted(counts):
        ns.append(E("tagUsage", gi=gi, occurs=str(counts[gi])))
    td.append(ns)
    return td


def build_corpus(term_bounds, components, totals, tag_counts, out_path,
                 sitting_dates=None):
    """term_bounds: {legislatura_uri: (minYYYYMMDD, maxYYYYMMDD)}
       components:  list of (relative_href, legislatura_uri) in corpus order
       totals:      {"speeches": int, "words": int}
       tag_counts:  {gi: occurs}
       sitting_dates: every converted sitting's YYYYMMDD, for the list of seats
    """
    all_dates = [d for b in term_bounds.values() for d in b]
    corpus_from = iso_date(min(all_dates))
    corpus_to = iso_date(max(all_dates))
    years = f"{min(all_dates)[:4]}-{max(all_dates)[:4]}"

    # terms in chronological order, and the distinct assemblies behind them
    terms = sorted(term_bounds, key=lambda u: term_bounds[u][0])
    bodies_it, bodies_en = [], []
    for leg_uri in terms:
        b_it, b_en = body_name(leg_uri)
        if b_it not in bodies_it:
            bodies_it.append(b_it)
            bodies_en.append(b_en)

    teiCorpus = E("teiCorpus", xml_lang="it", nsmap={None: TEI_NS, "xi": XI_NS})
    teiCorpus.set(XML_ID, CORPUS_PREFIX)

    header = E("teiHeader")
    fileDesc = E("fileDesc")

    ts = E("titleStmt")
    ts.append(E("title", main_title("it"), type="main", xml_lang="it"))
    ts.append(E("title", main_title("en"), type="main", xml_lang="en"))
    ts.append(E("title", f"Resoconti stenografici delle sedute ({years}): "
                + "; ".join(bodies_it), type="sub", xml_lang="it"))
    ts.append(E("title", f"Stenographic reports of the sittings ({years}): "
                + "; ".join(bodies_en), type="sub", xml_lang="en"))
    # one meeting per term, chronological
    for leg_uri in terms:
        term_id, chamber_ana, _cat, _it, _en = term_info(leg_uri)
        ts.append(E("meeting", ana=f"{chamber_ana} #parla.term #{term_id}",
                    corresp="#CD", n=term_number(leg_uri)))
    ts.extend(resp_stmts())
    ts.append(funder())
    fileDesc.append(ts)

    fileDesc.append(E("editionStmt", E("edition", EDITION)))

    ext = E("extent")
    for unit, key, it_word, en_word in [
        ("speeches", "speeches", "discorsi", "speeches"),
        ("words", "words", "parole", "words"),
    ]:
        q = totals[key]
        ext.append(E("measure", f"{format_quantity(q, 'it')} {it_word}",
                     unit=unit, quantity=str(q), xml_lang="it"))
        ext.append(E("measure", f"{format_quantity(q, 'en')} {en_word}",
                     unit=unit, quantity=str(q), xml_lang="en"))
    fileDesc.append(ext)

    fileDesc.append(_common_publication())

    sd = E("sourceDesc")
    bibl = E("bibl")
    bibl.append(E("title", "Resoconti stenografici delle sedute: "
                  + "; ".join(bodies_it), type="main", xml_lang="it"))
    bibl.append(E("title", "Stenographic reports of the sittings: "
                  + "; ".join(bodies_en), type="main", xml_lang="en"))
    bibl.append(E("idno", "http://dati.camera.it", type="URI", subtype="parliament"))
    bibl.append(E("date", f"{dotted_date(min(all_dates))} - {dotted_date(max(all_dates))}",
                  **{"from": corpus_from, "to": corpus_to}))
    sd.append(bibl)
    fileDesc.append(sd)
    header.append(fileDesc)

    # encodingDesc
    enc = E("encodingDesc")
    enc.append(_project_desc())
    edecl = E("editorialDecl")
    for tag, txt in [
        ("correction", "No correction of source texts was performed."),
        ("normalization", "Text has not been normalised, except for spacing."),
        ("hyphenation", "No end-of-line hyphens were present in the source."),
        ("quotation", "Quotation marks have been left in the text."),
        ("segmentation", "The texts are segmented into utterances (speeches) and "
                         "segments (corresponding to paragraphs in the source)."),
    ]:
        edecl.append(E(tag, E("p", txt, xml_lang="en")))
    enc.append(edecl)
    enc.append(_tag_usage(tag_counts))
    classDecl = E("classDecl")
    for tax in TAXONOMIES:
        classDecl.append(xinclude(tax))
    enc.append(classDecl)
    header.append(enc)

    # profileDesc
    prof = E("profileDesc")
    setdesc = E("settingDesc")
    setting = E("setting")
    # The schema allows exactly one <setting> with a single <date>, so the seats
    # are listed chronologically under the corpus-wide range; the components
    # carry the city that actually applies to their sitting.
    for city in seat_cities(sitting_dates or all_dates):
        setting.append(E("name", city, type="city"))
    setting.append(E("name", "Italia", type="country", key="IT"))
    setting.append(E("date", f"{dotted_date(min(all_dates))} - {dotted_date(max(all_dates))}",
                     **{"from": corpus_from, "to": corpus_to}))
    setdesc.append(setting)
    prof.append(setdesc)
    textClass = E("textClass")
    # Union of the terms' own categories, in a fixed order: the 1848-1948 part
    # spans bicameral and unicameral assemblies ("#parla.bi #parla.lower
    # #parla.uni"), the Republic only the bicameral lower house.
    cats = {c for leg_uri in terms for c in term_info(leg_uri)[2].split()}
    target = " ".join(c for c in ("#parla.bi", "#parla.lower", "#parla.uni")
                      if c in cats)
    textClass.append(E("catRef", scheme="#ParlaMint-taxonomy-parla.legislature",
                       target=target))
    prof.append(textClass)
    particDesc = E("particDesc")
    particDesc.append(xinclude(f"{CORPUS_PREFIX}-listOrg.xml"))
    particDesc.append(xinclude(f"{CORPUS_PREFIX}-listPerson.xml"))
    prof.append(particDesc)
    # Both languages, because `langUsage` declares the languages *used in the
    # document*, not the language of the speeches. The debates are Italian, but
    # the header is required to be bilingual -- the English main title (4.1.1),
    # the English <measure> of <extent> (4.1.3), <resp>, <orgName>, the
    # availability <p> -- so `xml:lang="en"` really does occur, and
    # `validate-parlamint.xsl` checks every @xml:lang against these @ident.
    lang = E("langUsage")
    lang.append(E("language", "italiano", ident="it", xml_lang="it"))
    lang.append(E("language", "inglese", ident="en", xml_lang="it"))
    lang.append(E("language", "francese", ident="fr", xml_lang="it"))
    lang.append(E("language", "tedesco", ident="de", xml_lang="it"))
    lang.append(E("language", "Italian", ident="it", xml_lang="en"))
    lang.append(E("language", "English", ident="en", xml_lang="en"))
    lang.append(E("language", "French", ident="fr", xml_lang="en"))
    lang.append(E("language", "German", ident="de", xml_lang="en"))
    prof.append(lang)
    header.append(prof)

    rev = E("revisionDesc")
    rev.append(E("change", E("name", "Sergio Picascia"),
                 ": Initial conversion from JSON.", when=PUBLISH_DATE))
    header.append(rev)

    teiCorpus.append(header)

    for href, _leg in components:
        teiCorpus.append(xinclude(href))

    serialize(teiCorpus, out_path)
    return teiCorpus
