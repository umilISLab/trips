"""The `GOV` organisation and the government offices its members held.

Everything here is derived from the dati.camera government register harvested by
`camera.fetch_register`, which for each office gives the cabinet
(`ocd:rif_governo`), the exact period, and a human-readable `rdfs:label`. The
register writes that label in two styles, and both are parsed by `office_it`:

  * Kingdom / Fascist era, role and organ separated by a colon --
    "Ministro: Ministero della Guerra, dal 19.07.1859 al 21.01.1860";
  * Republican era (from I De Gasperi on), the office already written out and
    the period parenthesised -- "Sottosegretario di Stato alla Marina
    (14.12.1945-13.07.1946)". These records leave `incaricoGovernativo` unset,
    which is why the label, not that predicate, is the source of truth here.

The Italian `<roleName>` is the registry's own wording, normalised only where
the colon style forces it (the organ's institution noun becomes the office
noun: "Ministero della Guerra" under "Ministro" reads "Ministro della Guerra").
The English one is composed from the office noun plus a translation of the
portfolio, keyed on a case- and preposition-normalised form so that the
registry's own spelling variants ("senza Portafoglio"/"senza portafoglio",
"Africa Italiana"/"Africa italiana") collapse onto one entry.
"""
from __future__ import annotations

import re

GOV_ID = "GOV"

# --- parsing the registry's office labels ----------------------------------

# ", dal 19.07.1859 al 21.01.1860" or " (14.12.1945-13.07.1946)"
_DATE_TAIL = re.compile(
    r"(,\s*dal\s.*$)|(\s*\(\d{2}\.\d{2}\.\d{4}\s*-\s*\d{2}\.\d{2}\.\d{4}\)\s*$)")
# Institution nouns that open an organ name; the office noun replaces them.
_ORGAN_LEADS = ["Alto Commissariato Aggiunto", "Alto Commissariato",
                "Commissariato", "Ministero", "Ministro"]
_PRESIDENZA = "Presidenza del Consiglio"
# Office nouns, longest first so "Sottosegretario di Stato" wins over
# "Sottosegretario" and "Commissario Aggiunto" over "Commissario".
_HEADS = ["Vice Presidente", "Presidente", "Ministro", "Sottosegretario di Stato",
          "Sottosegretario", "Alto Commissario", "Alto commissario",
          "Vice Commissario", "Commissario Aggiunto", "Commissario"]
# Modifiers that sit between the office noun and its portfolio.
_MODIFIERS = ["generale", "aggiunto"]


def office_it(label: str) -> str:
    """Registry label -> the office as a phrase: 'Ministro della Guerra'."""
    lab = _DATE_TAIL.sub("", label).strip()
    if ":" not in lab:
        return lab
    role, organ = (x.strip() for x in lab.split(":", 1))
    # A role that already names its own remit ("Sottosegretario per i danni di
    # guerra") is complete; appending the organ would say it twice.
    if " per " in role:
        return role
    if organ.startswith(_PRESIDENZA):
        rest = organ[len(_PRESIDENZA):].strip()
        if role in ("Presidente", "Vice Presidente"):
            return f"{role} del Consiglio {rest}".strip()
        return f"{role} alla {_PRESIDENZA} {rest}".strip()
    for lead in _ORGAN_LEADS:
        if organ == lead or organ.startswith(lead + " "):
            return f"{role} {organ[len(lead):].strip()}".strip()
    return f"{role} {organ}"


def split_office(phrase: str) -> tuple[str | None, str | None, str]:
    """'Commissario generale per i Carboni' -> ('Commissario', 'generale',
    'per i Carboni'). The head is None for a phrase we do not recognise."""
    for head in _HEADS:
        if phrase == head or phrase.startswith(head + " "):
            rest = phrase[len(head):].strip()
            for mod in _MODIFIERS:
                if rest.lower() == mod or rest.lower().startswith(mod + " "):
                    return head, rest[:len(mod)], rest[len(mod):].strip()
            return head, None, rest
    return None, None, phrase


# --- @role ------------------------------------------------------------------
# Guidelines 5.1.1: the obligatory pairs are head/member for the prime
# minister, deputyHead/member for his deputy, minister/member and
# deputyMinister/member. The commissioners have no counterpart in the ParlaMint
# vocabulary, so they are plain members whose <roleName> carries the office.
ROLE_OF_HEAD = {
    "Presidente": "head",
    "Vice Presidente": "deputyHead",
    "Ministro": "minister",
    "Sottosegretario": "deputyMinister",
    "Sottosegretario di Stato": "deputyMinister",
}

# --- English ----------------------------------------------------------------
HEAD_EN = {
    "Presidente": "President",
    "Vice Presidente": "Vice President",
    "Ministro": "Minister",
    "Sottosegretario": "Undersecretary of State",
    "Sottosegretario di Stato": "Undersecretary of State",
    "Alto Commissario": "High Commissioner",
    "Alto commissario": "High Commissioner",
    "Vice Commissario": "Deputy Commissioner",
    "Commissario Aggiunto": "Deputy Commissioner",
    "Commissario": "Commissioner",
}
MODIFIER_EN = {"generale": "General", "aggiunto": "Deputy"}

# Portfolio, keyed by `portfolio_key` (lower-cased, leading prepositions and
# articles removed) -> English name. Covers every office the corpus's speakers
# held between 1848 and 1948; `office_en` returns None for anything else rather
# than inventing a translation.
PORTFOLIO_EN = {
    "aeronautica": "the Air Force",
    "affari ecclesiastici e di grazia e giustizia": "Ecclesiastical Affairs and Justice",
    "affari esteri": "Foreign Affairs",
    "africa italiana": "Italian Africa",
    "agricoltura": "Agriculture",
    "agricoltura e commercio": "Agriculture and Commerce",
    "agricoltura e foreste": "Agriculture and Forestry",
    "agricoltura, industria e commercio": "Agriculture, Industry and Commerce",
    "alimentazione": "Food",
    "approvvigionamenti e consumi alimentari": "Food Supply and Consumption",
    "armi e munizioni": "Arms and Munitions",
    "armi e trasporti": "Arms and Transport",
    "assistenza civile propaganda interna": "Civil Assistance and Internal Propaganda",
    "assistenza militare e pensioni di guerra": "Military Assistance and War Pensions",
    "assistenza post-bellica": "Post-War Assistance",
    "assistenza postbellica": "Post-War Assistance",
    "belle arti e lo spettacolo": "Fine Arts and Entertainment",
    "bilancio": "the Budget",
    "carbone ed i combustibili nazionali": "Coal and National Fuels",
    "carboni": "Coal",
    "colonie": "the Colonies",
    "combustibili nazionali": "National Fuels",
    "commercio": "Commerce",
    "commercio con l'estero": "Foreign Trade",
    "comunicazioni": "Communications",
    "consiglio": "the Council of Ministers",
    "consulta": "the National Council",
    "consulta nazionale": "the National Council",
    "corporazioni": "Corporations",
    "costituente": "the Constituent Assembly",
    "costruzioni navali della marina mercantile": "Merchant Navy Shipbuilding",
    "cultura popolare": "Popular Culture",
    "danni di guerra": "War Damage",
    "difesa": "Defence",
    "economia nazionale": "the National Economy",
    "educazione nazionale": "National Education",
    "epurazione nazionale del fascismo": "the National Purge of Fascism",
    "ferrovie, motorizzazione civile": "Railways and Civil Motor Transport",
    "finanze": "Finance",
    "finanze e tesoro": "Finance and the Treasury",
    "giustizia e degli affari di culto": "Justice and Religious Affairs",
    "grazia e giustizia": "Justice",
    "grazia e giustizia e degli affari di culto": "Justice and Religious Affairs",
    "grazia e giustizia e degli affari ecclesiastici": "Justice and Ecclesiastical Affairs",
    "grazia e giustizia e dei culti": "Justice and Religious Affairs",
    "guerra": "War",
    "igiene e la salute pubblica": "Public Health and Hygiene",
    "igiene e la sanità pubblica": "Public Health and Hygiene",
    "industria e commercio": "Industry and Commerce",
    "industria e del commercio": "Industry and Commerce",
    "industria, del commercio e del lavoro": "Industry, Commerce and Labour",
    "interno": "the Interior",
    "istruzione pubblica": "Public Education",
    "italia occupata": "Occupied Italy",
    "lavori pubblici": "Public Works",
    "lavoro": "Labour",
    "lavoro e alla previdenza sociale": "Labour and Social Security",
    "lavoro e della previdenza sociale": "Labour and Social Security",
    "marina": "the Navy",
    "marina mercantile": "the Merchant Navy",
    "marina militare": "the Military Navy",
    "partito nazionale fascista": "the National Fascist Party",
    "poste e telecomunicazioni": "Posts and Telecommunications",
    "poste e telegrafi": "Posts and Telegraphs",
    "presidenza del consiglio": "the Presidency of the Council of Ministers",
    "produzione bellica": "War Production",
    "pubblica istruzione": "Public Education",
    "reduci": "Veterans",
    "ricostruzione": "Reconstruction",
    "ricostruzione delle terre liberate dal nemico":
        "the Reconstruction of the Territories Liberated from the Enemy",
    "scambi e le valute": "Foreign Exchange and Currency",
    "servizi della marina mercantile": "Merchant Navy Services",
    "sicilia": "Sicily",
    "stampa e la propaganda": "the Press and Propaganda",
    "stampa e le informazioni": "the Press and Information",
    "tesoro": "the Treasury",
    "trasporti": "Transport",
    "trasporti marittimi e ferroviari": "Maritime and Railway Transport",
    "turismo": "Tourism",
}

# Leading function words stripped to reach the portfolio key. Applied at most
# twice, so "per la Sicilia" reduces to "sicilia" but "poste e telegrafi" and
# "presidenza del consiglio" keep their internal prepositions.
_LEADING = {"a", "agli", "ai", "al", "all'", "alla", "alle", "degli", "dei",
            "del", "dell'", "della", "delle", "di", "per", "il", "lo", "la",
            "i", "gli", "le", "l'"}
# The register's own typo, in exactly one office name.
_TYPOS = {"delll'": "dell'"}


def portfolio_key(portfolio: str) -> str:
    """'per l'Africa italiana' -> 'africa italiana'."""
    s = " ".join(portfolio.split()).lower()
    for wrong, right in _TYPOS.items():
        s = s.replace(wrong, right)
    for _ in range(2):
        if s.endswith("'"):
            break
        head, _, rest = s.partition(" ")
        if head in _LEADING:
            s = rest
            continue
        # contracted forms carry their article: dell'interno, l'alimentazione
        m = re.match(r"^([a-z]+')(.*)$", s)
        if m and m.group(1) in _LEADING:
            s = m.group(2)
            continue
        break
    return s.strip()


# Offices that do not decompose into one head plus one portfolio.
OFFICE_EN = {
    "Vice Presidente e Ministro per la Costituente":
        "Vice President of the Council of Ministers and Minister for the "
        "Constituent Assembly",
}


# Additional portfolio names in the Republican register. Each English phrase
# is a translation of the Italian label. No cabinet or date is inferred.
_REPUBLIC_PORTFOLIOS = {
    "affari esteri e cooperazione internazionale": "Foreign Affairs and International Cooperation",
    "affari europei": "European Affairs",
    "affari regionali": "Regional Affairs",
    "affari regionali e autonomie": "Regional Affairs and Autonomies",
    "affari regionali e autonomie locali": "Regional Affairs and Local Autonomies",
    "affari regionali e problemi istituzionali": "Regional Affairs and Institutional Issues",
    "affari regionali e riforme istituzionali": "Regional Affairs and Institutional Reforms",
    "affari regionali, turismo e sport": "Regional Affairs, Tourism and Sport",
    "affari sociali": "Social Affairs",
    "ambiente": "the Environment",
    "ambiente e tutela del territorio": "the Environment and Land Protection",
    "ambiente e tutela del territorio e mare": "the Environment and Land and Sea Protection",
    "aree urbane": "Urban Areas",
    "attività produttive": "Productive Activities",
    "attuazione del programma": "Programme Implementation",
    "attuazione del programma di governo": "Implementation of the Government Programme",
    "beni culturali e ambientali": "Cultural and Environmental Heritage",
    "beni e attività culturali": "Cultural Heritage and Activities",
    "beni e attività culturali e turismo": "Cultural Heritage, Activities and Tourism",
    "bilancio e programmazione economica": "the Budget and Economic Planning",
    "coesione territoriale": "Territorial Cohesion",
    "commercio internazionale": "International Trade",
    "cooperazione internazionale e integrazione": "International Cooperation and Integration",
    "coordinamento della protezione civile": "Civil Protection Coordination",
    "coordinamento delle politiche comunitarie": "Coordination of European Community Policies",
    "coordinamento di iniziative nel settore del turismo": "Coordination of Tourism Initiatives",
    "cultura": "Culture",
    "diritti e pari opportunità": "Rights and Equal Opportunities",
    "disabilità e famiglia": "Disability and the Family",
    "economia e finanze": "the Economy and Finance",
    "famiglia e disabilità": "the Family and Disability",
    "famiglia e solidarietà sociale": "the Family and Social Solidarity",
    "funzione pubblica": "the Civil Service",
    "gioventù": "Youth",
    "giustizia": "Justice",
    "imprese e made in italy": "Enterprises and Made in Italy",
    "industria, commercio e artigianato": "Industry, Commerce and Crafts",
    "industria, commercio, artigianato e commercio con l'estero":
        "Industry, Commerce, Crafts and Foreign Trade",
    "infrastrutture": "Infrastructure",
    "infrastrutture e mobilità sostenibili": "Sustainable Infrastructure and Mobility",
    "infrastrutture e trasporti": "Infrastructure and Transport",
    "innovazione e tecnologie": "Innovation and Technology",
    "innovazione tecnologica e digitalizzazione": "Technological Innovation and Digitalisation",
    "integrazione": "Integration",
    "interventi straordinari nel mezzogiorno": "Special Measures for Southern Italy",
    "istruzione": "Education",
    "istruzione, università e ricerca": "Education, Universities and Research",
    "italiani all'estero e immigrazione": "Italians Abroad and Immigration",
    "italiani nel mondo": "Italians Worldwide",
    "lavoro e politiche sociali": "Labour and Social Policies",
    "lavoro, salute e politiche sociali": "Labour, Health and Social Policies",
    "pari opportunità": "Equal Opportunities",
    "pari opportunità e famiglia": "Equal Opportunities and the Family",
    "pari opportunità, sport e politiche giovanili": "Equal Opportunities, Sport and Youth Policies",
    "partecipazioni statali": "State Holdings",
    "politiche agricole": "Agricultural Policies",
    "politiche agricole alimentari e forestali": "Agricultural, Food and Forestry Policies",
    "politiche agricole alimentari, forestali e turismo": "Agricultural, Food and Forestry Policies and Tourism",
    "politiche agricole e forestali": "Agricultural and Forestry Policies",
    "politiche comunitarie": "European Community Policies",
    "politiche dell'unione europea": "European Union Policies",
    "politiche europee": "European Policies",
    "politiche giovanili e attività sportive": "Youth Policies and Sporting Activities",
    "politiche giovanili e sport": "Youth Policies and Sport",
    "politiche per i giovani": "Youth Policies",
    "politiche per la famiglia": "Family Policies",
    "problemi delle aree urbane": "Urban Issues",
    "pubblica amministrazione": "Public Administration",
    "pubblica amministrazione e innovazione": "Public Administration and Innovation",
    "pubblica amministrazione e semplificazione": "Public Administration and Simplification",
    "rapporti con il parlamento": "Relations with Parliament",
    "rapporti con il parlamento e coordinamento dell'attività di governo":
        "Relations with Parliament and Coordination of Government Activities",
    "rapporti con il parlamento e democrazia diretta": "Relations with Parliament and Direct Democracy",
    "rapporti con il parlamento e riforme istituzionali": "Relations with Parliament and Institutional Reforms",
    "rapporti con le regioni": "Relations with the Regions",
    "rapporti con le regioni e coesione territoriale": "Relations with the Regions and Territorial Cohesion",
    "ricerca scientifica e tecnologica": "Scientific and Technological Research",
    "riforme costituzionali": "Constitutional Reforms",
    "riforme costituzionali e rapporti con il parlamento": "Constitutional Reforms and Relations with Parliament",
    "riforme e innovazioni nella pubblica amministrazione": "Reform and Innovation in Public Administration",
    "riforme istituzionali": "Institutional Reforms",
    "riforme istituzionali e devoluzione": "Institutional Reforms and Devolution",
    "riforme istituzionali ed elettorali": "Institutional and Electoral Reforms",
    "riforme per il federalismo": "Federal Reforms",
    "riordinamento delle partecipazioni statali": "Reorganisation of State Holdings",
    "risorse agricole, alimentari e forestali": "Agricultural, Food and Forestry Resources",
    "salute": "Health",
    "sanità": "Health",
    "semplificazione e pubblica amministrazione": "Simplification and Public Administration",
    "semplificazione normativa": "Regulatory Simplification",
    "solidarietà sociale": "Social Solidarity",
    "sud": "Southern Italy",
    "sud e coesione territoriale": "Southern Italy and Territorial Cohesion",
    "sviluppo e coesione territoriale": "Development and Territorial Cohesion",
    "sviluppo economico": "Economic Development",
    "tesoro, bilancio e programmazione economica": "the Treasury, the Budget and Economic Planning",
    "trasporti e aviazione civile": "Transport and Civil Aviation",
    "trasporti e navigazione": "Transport and Shipping",
    "turismo e spettacolo": "Tourism and Entertainment",
    "turismo e sport": "Tourism and Sport",
    "università e ricerca": "Universities and Research",
    "università e ricerca scientifica e tecnologica": "Universities and Scientific and Technological Research",
}

# Work around spelling and punctuation variants for translation only. Keep the
# original label, @role and the register's affiliation structure unchanged.
_REPUBLIC_ALIASES = {
    "agricolture e foreste": "agricoltura e foreste",
    "beni culturali ed ambientali": "beni culturali e ambientali",
    "consiglio dei ministri": "consiglio",
    "grazie e giustizia": "grazia e giustizia",
    "igiene e sanità pubblica": "igiene e la sanità pubblica",
    "lavoro e previdenza sociale": "lavoro e della previdenza sociale",
    "partecipazione statali": "partecipazioni statali",
    "politiche agricole, alimentari e forestali": "politiche agricole alimentari e forestali",
    "presidenza del consiglio dei ministri": "presidenza del consiglio",
    "publbica istruzione": "pubblica istruzione",
    "traporti e aviazione civile": "trasporti e aviazione civile",
    "turismo e spettaciolo": "turismo e spettacolo",
    "università, ricerca scientifica e tecnologica": "università e ricerca scientifica e tecnologica",
}

_REPUBLIC_HEADS = {
    "vice presidente": "Vice President",
    "vicepresidente": "Vice President",
    "presidente": "President",
    "vice ministro": "Deputy Minister",
    "viceministro": "Deputy Minister",
    "ministro": "Minister",
    "ministron": "Minister",
    "sottosegretario di stato": "Undersecretary of State",
    "sottosegretari di stato": "Undersecretary of State",
    "sottosegretario dii stato": "Undersecretary of State",
    "alto commissariato": "High Commission",
    "vice alto commissario": "Deputy High Commissioner",
}


def _republic_office_en(phrase: str) -> str | None:
    """Translate a known Republican title without normalising the Italian record."""
    label = " ".join(phrase.lower().replace("’", "'").split())
    label = (label.replace("dellì'", "dell'").replace("universita'", "università")
             .replace("università'", "università").replace("sanita'", "sanità"))
    for prefix, english in _REPUBLIC_HEADS.items():
        if label == prefix or label.startswith(prefix + " "):
            label = label[len(prefix):].strip()
            if label == "senza portafoglio" or label.startswith("senza portafoglio "):
                english += " without Portfolio"
                label = label[len("senza portafoglio"):].lstrip(" -")
            if not label:
                return english
            # Reduce "dell'Economia e delle Finanze" and "all'Economia e alle
            # Finanze" to the same entry. Preserve internal noun complements.
            label = re.sub(r"^(allo|dello) ", "", label)
            label = portfolio_key(label)
            label = re.sub(
                r"( e |, )(?:dell'|all'|l'|(?:per )?(?:ai|al|alla|alle|dei|del|della|delle|dello|i|il|la|le|lo) )",
                r"\1", label)
            key = _REPUBLIC_ALIASES.get(label, label)
            portfolio = PORTFOLIO_EN.get(key) or _REPUBLIC_PORTFOLIOS.get(key)
            if portfolio is None:
                return None
            prep = "of" if english in ("President", "Vice President") else "for"
            return f"{english} {prep} {portfolio}"
    return None


def office_en(phrase: str) -> str | None:
    """Preserve existing translations and omit a label for an unknown portfolio."""
    if phrase in OFFICE_EN:
        return OFFICE_EN[phrase]
    head, modifier, portfolio = split_office(phrase)
    if head is None:
        return _republic_office_en(phrase)
    head_en = HEAD_EN[head]
    if modifier:
        head_en = f"{head_en} {MODIFIER_EN[modifier]}"
    if not portfolio:
        return head_en
    if portfolio_key(portfolio) in ("senza portafoglio", "senza portafoglio."):
        return f"{head_en} without Portfolio"
    en = PORTFOLIO_EN.get(portfolio_key(portfolio))
    if en is None:
        return _republic_office_en(phrase)
    # "President of the Council of Ministers", not "for".
    prep = "of" if head in ("Presidente", "Vice Presidente") else "for"
    return f"{head_en} {prep} {en}"


# --- the cabinets themselves ------------------------------------------------

_GOV_LABEL = re.compile(r"^\s*([IVXLC]+)\s*Governo\s*(.+?)\s*\(")


def gov_id(governo_uri: str) -> str:
    """http://dati.camera.it/ocd/governo.rdf/gr10 -> GOV.gr10"""
    return f"{GOV_ID}.{governo_uri.rsplit('/', 1)[-1]}"


def gov_labels(label: str) -> tuple[str, str]:
    """'II Governo Depretis (26.12.1877 - 24.03.1878)' ->
    ('II Governo Depretis', 'II Depretis Government').

    The parenthesised period is dropped: the <event> states it in @from/@to.
    The English keeps the Roman numeral in front, as the term labels in
    `listOrg` already do ('IX Legislative Term of the Kingdom of Italy').
    """
    m = _GOV_LABEL.match(label)
    if not m:
        clean = label.split("(")[0].strip()
        return clean, clean
    num, name = m.group(1), m.group(2).strip()
    return f"{num} Governo {name}", f"{num} {name} Government"
