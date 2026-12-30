"""Build the ParlaMint-IT-CD-listPerson.xml file.

One <person> per distinct camera persona URI seen in the corpus. Utterances whose
speaker could not be resolved carry no @who at all, so no placeholder person is
emitted for them. Biographical data (sex, birth, death, name parts) comes from the
Wikidata enrichment cache. No party affiliations are emitted: for almost the
whole period Wikidata's P102 records a historiographic tendency rather than
membership of an organisation (PLAN 2.2 b).

Chamber and government affiliations come from the dati.camera register
(`camera.fetch_register`), which dates them to the day and names the term or
cabinet each belongs to. Where the register knows no mandate for a term the
speaker demonstrably spoke in -- the 186 personas of the 1.2 B audit -- the
speech-derived membership is kept, undated, rather than dropped: they did
speak. Senate mandates yield no affiliation, this corpus declaring no Senate
org; a senator who addressed the Chamber did so as a member of the government,
and that office is recorded.
"""
from __future__ import annotations

from .common import (E, XML_ID, TEI_NS, CORPUS_PREFIX, OPEN, period_atts, person_id_from_uri,
                     term_id_from_uri, valid_when, iso_date, serialize)
from .camera import title_name
from .government import GOV_ID, ROLE_OF_HEAD, gov_id, office_en, office_it, split_office
from .wikidata import clean_name


def _pers_name(raw_label, enrich_rec, camera_rec):
    """Build <persName>.

    Name parts: Wikidata given/family where present, gaps filled from the
    dati.camera registry (canonical ALL-CAPS cognome/nome, title-cased).
    Only when neither source yields both parts does the raw transcription
    label survive as a <term> (the schema requires surname AND forename)."""
    forename = surname = None
    if enrich_rec:
        # clean_name also guards caches written before the sanitising landed
        forename = clean_name(enrich_rec.get("forename"))
        surname = clean_name(enrich_rec.get("surname"))
    if camera_rec:
        surname = surname or title_name(camera_rec.get("cognome"))
        forename = forename or title_name(camera_rec.get("nome"))
    sup = (camera_rec or {}).get("supplement") or {}
    if (sup.get("override") or not (forename and surname)) and sup.get("surname") and sup.get("forename"):
        # both parts from one source (a Wikidata label or the printed name,
        # see convert/supplement.py), never one from each
        surname, forename = sup["surname"], sup["forename"]
    pn = E("persName")
    if forename and surname:
        pn.append(E("surname", surname))
        pn.append(E("forename", forename))
    else:
        # Unparseable: keep the raw transcription label (or QID) as a term.
        pn.append(E("term", sup.get("term") or raw_label or "unknown"))
    return pn


UNDATED = []           # register records whose own dates cannot be believed
# A mandate may legitimately fall outside its own term: a deputy is elected
# before the Chamber is constituted, and the office lags a cabinet's fall by a
# few days. Measured over the 16,381 Chamber mandates, those excursions are all
# within 180 days, while the century typos in the register ("19531120" for an
# 1853 mandate, "19571025" for an 1857 one) are 10 to 100 years out. A year is
# the gap between the two populations.
_SLACK_YEARS = 1


def _far_outside(date, lo, hi):
    year = int(date[:4])
    return year + _SLACK_YEARS < int(lo[:4]) or year - _SLACK_YEARS > int(hi[:4])


def _dates(rec, within=None):
    """@from/@to for a register period, dropping whatever the registry cannot
    be believed about -- the membership is real, the dates may not be, and a
    date is better absent than invented or silently reversed. A period that
    ends before it begins goes entirely (14 such records); an endpoint years
    away from the term or cabinet the same record assigns it to goes alone."""
    frm, to = rec["from"], rec["to"]
    if frm > to:
        UNDATED.append(rec)
        return {}
    out = period_atts(frm, to)
    if within:
        for att, value in (("from", frm), ("to", to)):
            if att in out and _far_outside(value, *within):
                UNDATED.append(rec)
                del out[att]
    return out


def _merge(periods):
    """Union of (from, to) pairs that overlap or touch, chronologically.

    The register can hold several mandates for one deputy in one term -- a
    resignation and a by-election, a dual seat resolved a fortnight later --
    and they routinely overlap by days. Left as separate affiliations they
    would be an error under the ParlaMint affiliation checks, so touching runs
    become one; a genuine gap within a term still yields two.
    """
    merged = []
    for frm, to in sorted(periods):
        if merged and frm <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], to)
        else:
            merged.append([frm, to])
    return [tuple(m) for m in merged]


_REGNO_30 = "http://dati.camera.it/ocd/legislatura.rdf/regno_30"
_CAMERA_FASCI = "http://dati.camera.it/ocd/legislatura.rdf/camera_fasci"


def _spoke_as_other(camera_uri, register, term):
    """True if the person held a government office or a Senate mandate at any
    time within `term` ((from, to) as YYYYMMDD)."""
    if not term or not register:
        return False
    lo, hi = term
    recs = list(register.get("government", {}).get(camera_uri, ()))
    recs += [m for m in register.get("mandates", {}).get(camera_uri, ())
             if m["body"] == "senato"]
    return any(r["from"] <= hi and r["to"] >= lo for r in recs)


def _chamber_affiliations(camera_uri, spoken_terms, register, declared_terms):
    """<affiliation ref="#CD"> for one person: one per continuous run of
    registered Chamber mandates within a term, dated, plus an undated one for
    any term they spoke in that the register does not cover.
    Returns (elements, n_registered, n_fallback)."""
    dated, undated = {}, set()
    for rec in (register or {}).get("mandates", {}).get(camera_uri, ()):
        if rec["body"] != "camera" or rec["leg"] not in declared_terms:
            continue
        d = _dates(rec, declared_terms[rec["leg"]])
        if "from" in d and ("to" in d or rec["to"] == OPEN):
            dated.setdefault(rec["leg"], set()).add((d["from"], d.get("to", OPEN)))
        else:
            undated.add(rec["leg"])

    out, registered = [], 0
    for leg_uri in sorted(set(dated) | undated):
        ana = f"#{term_id_from_uri(leg_uri)}"
        spans = _merge(dated.get(leg_uri, ()))
        for frm, to in spans:
            atts = {"from": frm} if to == OPEN else {"from": frm, "to": to}
            out.append(E("affiliation", ref="#CD", role="member", ana=ana, **atts))
        # An undated mandate adds nothing where a dated one already stands for
        # the same term -- it would merely contain it.
        if not spans:
            out.append(E("affiliation", ref="#CD", role="member", ana=ana))
        registered += max(len(spans), 1)

    covered = set(dated) | undated
    # The Camera dei Fasci sittings carry their own term (`camera_fasci`), but
    # the register files their members' mandates under the XXX legislature
    # (`regno_30`), the same assembly: a mandate there covers them.
    if _REGNO_30 in covered:
        covered.add(_CAMERA_FASCI)
    extra = sorted(set(spoken_terms) - covered)
    # S7: whoever spoke in a term without a Chamber mandate in it, but held a
    # government office or a Senate seat during it, spoke as such -- not as a
    # member of the Chamber, so no membership is inferred for them.
    extra = [leg for leg in extra
             if not _spoke_as_other(camera_uri, register, declared_terms.get(leg))]
    for leg_uri in extra:
        out.append(E("affiliation", ref="#CD", role="member",
                     ana=f"#{term_id_from_uri(leg_uri)}"))
    return out, registered, len(extra)


def _office_affiliations(camera_uri, register, declared_governments):
    """<affiliation ref="#GOV"> for one person: a plain membership of the
    cabinet plus, where the office maps onto a ParlaMint role, a second one
    naming it (guidelines 5.1.1 -- membership is not implied by the role).
    The commissioners have no such role, so their <roleName> rides on the
    membership itself rather than being lost.

    Holding two offices in one cabinet over the same days -- Depretis was his
    own minister of finance while prime minister -- yields two named
    affiliations but only one membership.
    """
    out, seen, spans = [], set(), {}
    for rec in (register or {}).get("government", {}).get(camera_uri, ()):
        if rec["gov"] not in declared_governments or not rec["label"]:
            continue
        name_it = office_it(rec["label"])
        key = (rec["gov"], rec["from"], rec["to"], name_it)
        if key in seen:
            continue
        seen.add(key)
        head, _mod, _portfolio = split_office(name_it)
        role = ROLE_OF_HEAD.get(head)
        dates = _dates(rec, declared_governments[rec["gov"]])
        ana = f"#{gov_id(rec['gov'])}"
        named = E("affiliation", ref=f"#{GOV_ID}",
                  role=role or "member", ana=ana, **dates)
        named.append(E("roleName", name_it, xml_lang="it"))
        name_en = office_en(name_it)
        if name_en:
            named.append(E("roleName", name_en, xml_lang="en"))
        out.append(named)
        if role:
            # One membership per cabinet, spanning every office held in it:
            # two portfolios with different start dates would otherwise give
            # two memberships, one nested inside the other.
            spans.setdefault(rec["gov"], []).append(dates)
    for gov_uri, periods in spans.items():
        dates = ({"from": min(d["from"] for d in periods),
                  "to": max(d["to"] for d in periods)}
                 if all("from" in d and "to" in d for d in periods) else {})
        if not dates and all("from" in d for d in periods) and \
                any(r["to"] == OPEN for r in register["government"][camera_uri]
                    if r["gov"] == gov_uri):
            dates = {"from": min(d["from"] for d in periods)}   # still in office
        out.append(E("affiliation", ref=f"#{GOV_ID}", role="member",
                     ana=f"#{gov_id(gov_uri)}", **dates))
    return out


def build_list_person(speakers: dict, enrich: dict, out_path: str,
                      camera_names: dict | None = None,
                      register: dict | None = None,
                      declared_terms: dict | None = None,
                      declared_governments: dict | None = None):
    """speakers: {camera_uri: {"label": str, "qid": str|None,
                                "terms": set[legislatura_uri]}}
       enrich:   {qid: {sex,birth,death,forename,surname}}
       camera_names: {camera_uri: {"cognome": str|None, "nome": str|None}}
       register: the dati.camera office register (`camera.fetch_register`)
       declared_terms / declared_governments: {uri: (from, to)} of the <event>s
           listOrg actually declares -- an @ana pointing outside them would not
           resolve, an office held after the corpus ends is not this corpus's
           business, and an affiliation dated outside its own event is a
           registry typo"""
    camera_names = camera_names or {}
    declared_terms = declared_terms or {}
    declared_governments = declared_governments or {}
    UNDATED.clear()
    stats = {"registered": 0, "fallback": 0, "offices": 0}
    root = E("listPerson", xml_lang="it", nsmap={None: TEI_NS})
    root.set(XML_ID, f"{CORPUS_PREFIX}-listPerson")
    root.append(E("head", "Lista dei relatori", xml_lang="it"))
    root.append(E("head", "List of speakers", xml_lang="en"))

    for camera_uri in sorted(speakers, key=person_id_from_uri):
        info = speakers[camera_uri]
        qid = info.get("qid")
        rec = enrich.get(qid) if qid else None

        person = E("person")
        person.set(XML_ID, person_id_from_uri(camera_uri))
        person.append(_pers_name(info.get("label"), rec,
                                 camera_names.get(camera_uri)))

        # sex (mandatory)
        person.append(E("sex", value=(rec or {}).get("sex", "U")))

        # birth / death (only when the date is schema-valid)
        birth = valid_when(rec.get("birth")) if rec else None
        death = valid_when(rec.get("death")) if rec else None
        if birth:
            person.append(E("birth", when=birth))
        if death:
            person.append(E("death", when=death))

        # membership of the Chamber and of the government, from the register
        chamber, n_reg, n_fb = _chamber_affiliations(
            camera_uri, info.get("terms", ()), register, declared_terms)
        person.extend(chamber)
        stats["registered"] += n_reg
        stats["fallback"] += n_fb
        offices = _office_affiliations(camera_uri, register, declared_governments)
        person.extend(offices)
        stats["offices"] += len(offices)

        # identifiers
        if qid:
            person.append(E("idno", f"http://www.wikidata.org/entity/{qid}",
                            type="URI", subtype="wikimedia"))
        person.append(E("idno", camera_uri, type="URI", subtype="parliament"))

        root.append(person)

    print(f"[persons] Chamber affiliations: {stats['registered']} from the "
          f"register (dated), {stats['fallback']} speech-derived (undated); "
          f"{stats['offices']} government affiliations; "
          f"{len(UNDATED)} records left undated (registry dates run backwards "
          f"or outside their own term)")
    serialize(root, out_path)
    return root
