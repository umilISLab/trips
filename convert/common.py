"""Shared constants and helpers for the ParlaMint-IT-CD conversion."""
from __future__ import annotations

import re
from lxml import etree

# ---------------------------------------------------------------------------
# Namespaces
# ---------------------------------------------------------------------------
TEI_NS = "http://www.tei-c.org/ns/1.0"
XML_NS = "http://www.w3.org/XML/1998/namespace"
XI_NS = "http://www.w3.org/2001/XInclude"
NSMAP = {None: TEI_NS}
NSMAP_XI = {None: TEI_NS, "xi": XI_NS}

XML_ID = f"{{{XML_NS}}}id"
XML_LANG = f"{{{XML_NS}}}lang"

CORPUS_PREFIX = "ParlaMint-IT-CD"
EDITION = "5.0"

# Corpus "stamp": the guidelines (4.1.1) require every main title to end with it,
# and `validate-parlamint.xsl` enforces the pattern
#   [^ ]+( [^ ]+)? parliamentary corpus {id} \[ParlaMint( SAMPLE)?\]$
# on the English one. The annotated corpus will use "[ParlaMint.ana]".
STAMP = "[ParlaMint]"
CORPUS_TITLE = {"it": "Corpus parlamentare storico italiano",
                "en": "Italian historical parliamentary corpus"}


def main_title(lang: str, *parts: str) -> str:
    """'<corpus name> ParlaMint-IT-CD[, part, ...] [ParlaMint]'.

    The corpus name must stay at two words at most: the validator's title
    pattern only allows `[^ ]+( [^ ]+)?` before 'parliamentary corpus'.
    """
    head = f"{CORPUS_TITLE[lang]} {CORPUS_PREFIX}"
    if parts:
        head += ", " + ", ".join(parts)
    return f"{head} {STAMP}"

# ---------------------------------------------------------------------------
# Element construction helpers
# ---------------------------------------------------------------------------

def E(tag, *children, nsmap=None, **attrs):
    """Create a TEI element. Attribute keys may use 'xml:id'/'xml:lang' shortcuts.

    Root elements should pass nsmap={None: TEI_NS} (plus 'xi' where XIncludes are
    used) so the document serialises with the default TEI namespace and no prefixes;
    children created with the default nsmap inherit it.
    """
    el = etree.Element(f"{{{TEI_NS}}}{tag}", nsmap=nsmap)
    for k, v in attrs.items():
        if v is None:
            continue
        if k == "xml_id":
            el.set(XML_ID, v)
        elif k == "xml_lang":
            el.set(XML_LANG, v)
        else:
            el.set(k, str(v))
    for c in children:
        if c is None:
            continue
        if isinstance(c, str):
            c = clean_xml_text(c)
            # set as text of last child or element text
            if len(el):
                el[-1].tail = (el[-1].tail or "") + c
            else:
                el.text = (el.text or "") + c
        else:
            el.append(c)
    return el


# Characters not allowed in XML 1.0 (control chars except tab/LF/CR, etc.).
_INVALID_XML_RE = re.compile(
    "[^\x09\x0A\x0D\x20-퟿-�\U00010000-\U0010FFFF]")


def clean_xml_text(s: str) -> str:
    """Strip characters that lxml/XML 1.0 rejects (NULL bytes, control chars)
    that the OCR pipeline sometimes leaves in the source text."""
    return _INVALID_XML_RE.sub("", s)


def xinclude(href):
    el = etree.Element(f"{{{XI_NS}}}include")
    el.set("href", href)
    return el


# ---------------------------------------------------------------------------
# Roman numerals (for term labels)
# ---------------------------------------------------------------------------
_ROMAN = [
    (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
    (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
]


def roman(n: int) -> str:
    out = []
    for val, sym in _ROMAN:
        while n >= val:
            out.append(sym)
            n -= val
    return "".join(out)


# ---------------------------------------------------------------------------
# Legislature / term modelling
# ---------------------------------------------------------------------------

def term_id_from_uri(legislatura_uri: str) -> str:
    """http://dati.camera.it/ocd/legislatura.rdf/regno_11 -> TERM.regno_11"""
    tail = legislatura_uri.rsplit("/", 1)[-1]
    return f"TERM.{tail}"


# Legislatures I-VII (1848-05-08 .. 1860-12-28) are the Subalpine Parliament of
# the Kingdom of Sardinia. Legislature VIII opened on 1861-02-18 and became the
# first parliament of the Kingdom of Italy on 1861-03-17, keeping the Sardinian
# numbering -- which is why the split is at VII and not at the proclamation.
# `subcorpus_id` below draws the same line.
SARDINIA_LAST_TERM = 7


def term_info(legislatura_uri: str):
    """Return (term_id, chamber_ana, catref_target, it_label, en_label).

    chamber_ana is the leading category used in meeting/@ana (#parla.lower or
    #parla.uni); catref_target is the value for the corpus/component catRef.
    """
    tail = legislatura_uri.rsplit("/", 1)[-1]
    term_id = f"TERM.{tail}"
    if tail.startswith("regno_"):
        n = int(tail.split("_")[1])
        r = roman(n)
        if n <= SARDINIA_LAST_TERM:
            realm_it, realm_en = "del Regno di Sardegna", "of the Kingdom of Sardinia"
        else:
            realm_it, realm_en = "del Regno d'Italia", "of the Kingdom of Italy"
        return (term_id, "#parla.lower", "#parla.bi #parla.lower",
                f"{r} Legislatura {realm_it}",
                f"{r} Legislative Term {realm_en}")
    if tail.startswith("repubblica_"):
        n = int(tail.split("_")[1])
        r = roman(n)
        return (term_id, "#parla.lower", "#parla.bi #parla.lower",
                f"{r} Legislatura della Repubblica Italiana",
                f"{r} Legislative Term of the Italian Republic")
    if tail == "costituente":
        return (term_id, "#parla.uni", "#parla.uni",
                "Assemblea Costituente", "Constituent Assembly")
    if tail == "consulta_nazionale":
        return (term_id, "#parla.uni", "#parla.uni",
                "Consulta Nazionale", "National Council")
    if tail == "camera_fasci":
        return (term_id, "#parla.uni", "#parla.uni",
                "Camera dei Fasci e delle Corporazioni",
                "Chamber of Fasces and Corporations")
    # fallback
    return (term_id, "#parla.uni", "#parla.uni", tail, tail)


def body_name(legislatura_uri: str) -> tuple[str, str]:
    """(it, en) name of the assembly that sat in this term.

    Used wherever the corpus has to name the institution rather than the term:
    the first <meeting>, the sub-titles and the source bibl.
    """
    tail = legislatura_uri.rsplit("/", 1)[-1]
    if tail.startswith("regno_"):
        if int(tail.split("_")[1]) <= SARDINIA_LAST_TERM:
            return ("Camera dei deputati del Regno di Sardegna",
                    "Chamber of Deputies of the Kingdom of Sardinia")
        return ("Camera dei deputati del Regno d'Italia",
                "Chamber of Deputies of the Kingdom of Italy")
    if tail.startswith("repubblica_"):
        return ("Camera dei deputati della Repubblica Italiana",
                "Chamber of Deputies of the Italian Republic")
    if tail == "costituente":
        return ("Assemblea Costituente", "Constituent Assembly")
    if tail == "consulta_nazionale":
        return ("Consulta Nazionale", "National Council")
    if tail == "camera_fasci":
        return ("Camera dei Fasci e delle Corporazioni",
                "Chamber of Fasces and Corporations")
    return ("Camera dei deputati", "Chamber of Deputies")


def term_short(legislatura_uri: str) -> tuple[str, str] | None:
    """(it, en) short term label ('IX Legislatura' / 'Term 9'), or None for the
    assemblies that carry no term number -- there `body_name` already says it."""
    tail = legislatura_uri.rsplit("/", 1)[-1]
    m = re.match(r"(regno|repubblica)_(\d+)$", tail)
    if not m:
        return None
    n = int(m.group(2))
    return (f"{roman(n)} Legislatura", f"Term {n}")


# ---------------------------------------------------------------------------
# Seat of the Chamber
# ---------------------------------------------------------------------------
# Both transfers of the capital fall inside a parliamentary recess, so a date
# threshold partitions the corpus with no ambiguous sitting:
#   * last sitting in Turin      1865-05-16, first in Florence 1865-11-18
#     (that day's transcript places the Chamber in the "Sala dei Cinquecento
#     nel palazzo Vecchio in Firenze");
#   * last sitting in Florence   1871-06-24, first in Rome     1871-11-27
#     (the throne speech opening the first Roman session).
# Date-driven, not legislature-driven: legislature VIII is a Kingdom-of-Italy
# term that sat in Turin, and the dati.camera registry duplicates legislature X
# under IX, so term boundaries cannot be trusted here.
SEATS = [("18711127", "Roma"), ("18651118", "Firenze"), ("18480508", "Torino")]


def seat_city(yyyymmdd: str) -> str:
    """City the Chamber sat in on that date."""
    s = str(yyyymmdd)
    for start, city in SEATS:
        if s >= start:
            return city
    return SEATS[-1][1]


def seat_cities(dates) -> list[str]:
    """Distinct seats over a set of sitting dates, in chronological order."""
    seen = {seat_city(d) for d in dates}
    return [city for _start, city in reversed(SEATS) if city in seen]


# ---------------------------------------------------------------------------
# Subcorpus (political-era) modelling
# ---------------------------------------------------------------------------
SUBCORPUS_LABELS = {
    "regno.sardegna": ("Regno di Sardegna", "Kingdom of Sardinia"),
    "regno.italia": ("Regno d'Italia", "Kingdom of Italy"),
    "consulta": ("Consulta Nazionale", "National Council"),
    "costituente": ("Assemblea Costituente", "Constituent Assembly"),
    "repubblica": ("Repubblica Italiana", "Italian Republic"),
}
# Display order for the taxonomy.
SUBCORPUS_ORDER = ["regno.sardegna", "regno.italia", "consulta",
                   "costituente", "repubblica"]


ASSEMBLY_PREFIX = "IT-CD-"


def subcorpus_id(legislatura_uri: str) -> str:
    """Map a legislature to its political-era *assembly* category id.

    Prefixed with the corpus code, as 4.2.4 requires of every corpus-specific
    taxonomy id -- the plain `reference`/`covid`/`war` ids belong to the shared
    subcorpus taxonomy, which this corpus no longer redefines."""
    tail = legislatura_uri.rsplit("/", 1)[-1]
    if tail.startswith("regno_"):
        n = int(tail.split("_")[1])
        return ASSEMBLY_PREFIX + ("regno.sardegna" if n <= 7 else "regno.italia")
    if tail == "camera_fasci":
        return ASSEMBLY_PREFIX + "regno.italia"
    if tail == "consulta_nazionale":
        return ASSEMBLY_PREFIX + "consulta"
    if tail == "costituente":
        return ASSEMBLY_PREFIX + "costituente"
    if tail.startswith("repubblica_"):
        return ASSEMBLY_PREFIX + "repubblica"
    return ASSEMBLY_PREFIX + "regno.italia"


def term_number(legislatura_uri: str) -> str | None:
    """Plain term number for meeting/@n ('4', not '04'), or None for the
    assemblies that have none -- @n is optional, so it is simply omitted."""
    tail = legislatura_uri.rsplit("/", 1)[-1]
    m = re.search(r"_(\d+)$", tail)
    return str(int(m.group(1))) if m else None


# ---------------------------------------------------------------------------
# Person id from camera URI
# ---------------------------------------------------------------------------

def person_id_from_uri(uri: str) -> str:
    """http://dati.camera.it/ocd/persona.rdf/p28550 -> p28550"""
    return uri.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def word_count(text: str) -> int:
    return len(text.split())


def format_quantity(n: int, lang: str) -> str:
    """Group thousands the way ParlaMint does (`et:format-number` in
    parlamint-lib.xsl): '.' for Italian, ',' for English. Only the text content
    of <measure> is grouped; @quantity stays a plain integer."""
    grouped = f"{int(n):,}"
    return grouped.replace(",", ".") if lang == "it" else grouped


# Valid @when values: xsd:date (YYYY-MM-DD), xsd:gYearMonth (YYYY-MM), xsd:gYear (YYYY).
_WHEN_RE = re.compile(r"^-?\d{3,4}(-\d{2}(-\d{2})?)?$")


def valid_when(value):
    """Return the value if it is a schema-valid @when date, else None.

    Guards against Wikidata 'unknown value' blank nodes (.well-known/genid/...)
    and any other non-date strings leaking into birth/death dates."""
    if not value or not isinstance(value, str):
        return None
    return value if _WHEN_RE.match(value) else None


# End of a period still running (a term, a cabinet, a mandate): sorts after
# every date and is never written -- such an event or affiliation has no @to.
OPEN = "99991231"


def iso_date(yyyymmdd: str) -> str:
    s = str(yyyymmdd)
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"


def period_atts(frm: str | None, to: str | None) -> dict:
    """@from/@to for a YYYYMMDD period; an OPEN or missing end gives no @to."""
    out = {}
    if frm:
        out["from"] = iso_date(frm)
    if to and to != OPEN:
        out["to"] = iso_date(to)
    return out


def dotted_date(yyyymmdd: str) -> str:
    s = str(yyyymmdd)
    return f"{int(s[6:8])}.{int(s[4:6])}.{s[0:4]}"


CHAIR_RE = re.compile(r"\b(PRESIDENTE|VICEPRESIDENTE|VICE\s*PRESIDENTE|PRESIDENZA)\b")


def is_chair(speaker_label: str) -> bool:
    if not speaker_label:
        return False
    return bool(CHAIR_RE.search(speaker_label.upper()))


def serialize(tree_or_el, path):
    """Write an lxml element/tree to a file with XML declaration and indentation."""
    etree.indent(tree_or_el, space="   ")
    data = etree.tostring(
        tree_or_el, xml_declaration=True, encoding="UTF-8", pretty_print=True
    )
    with open(path, "wb") as fh:
        fh.write(data)
