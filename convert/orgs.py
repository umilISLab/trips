"""Build the ParlaMint-IT-CD-listOrg.xml file.

Contains:
  * one `government` org, which the guidelines (5.2.1) require of every corpus
    root and put first, whose <listEvent> holds every cabinet that overlaps the
    corpus as an <event> (referenced by the ministerial affiliations);
  * one `parliament` org (the Chamber / Constituent Assembly) whose <listEvent>
    holds every legislative term as an <event> (referenced by meeting/@ana and by
    person affiliations).

There are deliberately no `politicalParty` or `parliamentaryGroup` orgs: for
almost the whole period the Chamber had no party organisations to speak of.
See PLAN 2.2 b.
"""
from __future__ import annotations

from .common import (E, XML_ID, TEI_NS, CORPUS_PREFIX, term_info, iso_date, period_atts,
                     serialize)
from .government import GOV_ID, gov_id, gov_labels


def term_period(legislatura_uri, sitting_bounds, official):
    """(from, to) of a term as YYYYMMDD.

    The registry's own period -- constitution to dissolution -- widened to
    cover any sitting we hold outside it. The registry is the right source
    (mandate dates are stated against it, and a term outlives its last
    sitting by weeks), but it is not infallible: two sittings, 1853-11-21 and
    1860-12-28, fall a few days past the recorded end of their term, and the
    Camera dei Fasci has no registry entry at all.
    """
    lo, hi = sitting_bounds
    rec = (official or {}).get(legislatura_uri)
    if rec:
        lo, hi = min(lo, rec["from"]), max(hi, rec["to"])
    return lo, hi


def _term_event(legislatura_uri, bounds):
    term_id, _ana, _cat, it_label, en_label = term_info(legislatura_uri)
    frm, to = bounds
    ev = E("event", xml_id=term_id, corresp=legislatura_uri, **period_atts(frm, to))
    ev.append(E("label", it_label, xml_lang="it"))
    ev.append(E("label", en_label, xml_lang="en"))
    return ev


def _government_org(governments: dict[str, dict]):
    """The `government` org. Named for the institution rather than the state:
    the Council of Ministers is the one body that runs unbroken across the
    Kingdom of Sardinia, the Kingdom of Italy and the Republic, and it is what
    the "Presidente del Consiglio" of the transcripts presides over."""
    org = E("org", role="government")
    org.set(XML_ID, GOV_ID)
    org.append(E("orgName", "Consiglio dei ministri", full="yes", xml_lang="it"))
    org.append(E("orgName", "Council of Ministers", full="yes", xml_lang="en"))
    org.append(E("idno", "https://it.wikipedia.org/wiki/Consiglio_dei_ministri_"
                 "della_Repubblica_Italiana", type="URI", subtype="wikimedia"))
    org.append(E("idno", "https://en.wikipedia.org/wiki/Council_of_Ministers_(Italy)",
                 type="URI", subtype="wikimedia"))
    # The registry keeps two parallel cabinet series -- `gr*` for the Kingdom
    # (1848 .. De Gasperi I) and `g*` for the Republic (De Gasperi I .. ) -- so
    # the one cabinet that straddles the transition, I De Gasperi
    # (1945-12-10..1946-07-13), is recorded twice: `gr74` and `g55`. Declaring
    # both makes every minister in it hold two affiliations over identical
    # days, which `validate-parlamint-particDesc.xsl` reports as a collision.
    # Keep the `gr` record: 78 of the cabinets in range belong to that series
    # and it is contiguous, whereas `g55` is the redundant twin. The people are
    # not lost -- the two records list overlapping but different ministers, and
    # `persons.py` unions them onto the surviving id.
    seen_period: dict[tuple, str] = {}
    canonical = {}
    for uri, rec in governments.items():
        key = (rec["from"], rec["to"], rec["label"])
        first = seen_period.get(key)
        if first is None:
            seen_period[key] = uri
            canonical[uri] = uri
        else:
            # prefer the `gr` (Kingdom) id, which is the long contiguous series
            keep = first if "/gr" in first else uri
            drop = uri if keep is first else first
            seen_period[key] = keep
            canonical[drop] = keep
            canonical[keep] = keep

    list_event = E("listEvent")
    emitted = set()
    for uri in sorted(governments, key=lambda u: (governments[u]["from"], u)):
        if canonical.get(uri, uri) != uri or uri in emitted:
            continue
        emitted.add(uri)
        rec = governments[uri]
        it_label, en_label = gov_labels(rec["label"])
        ev = E("event", xml_id=gov_id(uri), **period_atts(rec["from"], rec["to"]))
        ev.append(E("label", it_label, xml_lang="it"))
        ev.append(E("label", en_label, xml_lang="en"))
        list_event.append(ev)
    org.append(list_event)
    return org


def build_list_org(term_bounds: dict[str, tuple[str, str]],
                   out_path: str,
                   governments: dict[str, dict] | None = None):
    """term_bounds: {legislatura_uri: (minYYYYMMDD, maxYYYYMMDD)}
       governments: {governo_uri: {label, from, to}}, already restricted to the
                    cabinets that overlap the corpus"""
    root = E("listOrg", xml_lang="it", nsmap={None: TEI_NS})
    root.set(XML_ID, f"{CORPUS_PREFIX}-listOrg")
    root.append(E("head", "Lista delle organizzazioni", xml_lang="it"))
    root.append(E("head", "List of organisations", xml_lang="en"))

    # --- the government (5.2.1: required, and first in the list) ---
    if governments:
        root.append(_government_org(governments))

    # --- the parliament (Chamber of Deputies / Constituent Assembly) ---
    parliament = E("org", role="parliament", ana="#parla.national #parla.lower")
    parliament.set(XML_ID, "CD")
    parliament.append(E("orgName", "Camera dei deputati", full="yes", xml_lang="it"))
    parliament.append(E("orgName", "Chamber of Deputies", full="yes", xml_lang="en"))
    parliament.append(E("idno", "https://it.wikipedia.org/wiki/Camera_dei_deputati",
                        type="URI", subtype="wikimedia"))
    list_event = E("listEvent")
    # chronological order of terms
    def _sort_key(uri):
        return term_bounds[uri][0]
    for leg_uri in sorted(term_bounds, key=_sort_key):
        list_event.append(_term_event(leg_uri, term_bounds[leg_uri]))
    parliament.append(list_event)
    root.append(parliament)

    serialize(root, out_path)
    return root
