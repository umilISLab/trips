"""Person-register coverage (Data Records; reviewer 3, R3.14): of the persons in
listPerson, the share with a Wikidata identifier, a known sex, a birth date and
a death date, and how their names are encoded.

Usage: python person_coverage.py [LISTPERSON ...]
(default: ParlaMint-IT-CD.TEI/ParlaMint-IT-CD-listPerson.xml). Several files are
pooled by person id, as the two corpora were before the merge.
"""
import os
import sys

from lxml import etree

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
NS = {"t": "http://www.tei-c.org/ns/1.0"}
XID = "{http://www.w3.org/XML/1998/namespace}id"


def main():
    paths = sys.argv[1:] or [os.path.join(ROOT, "ParlaMint-IT-CD.TEI", "ParlaMint-IT-CD-listPerson.xml")]
    persons = {}
    for p in paths:
        for el in etree.parse(p).iterfind(".//t:person", NS):
            persons.setdefault(el.get(XID), el)
    n = len(persons)
    wd = sum(any(i.get("subtype") == "wikimedia" for i in el.iterfind("t:idno", NS)) for el in persons.values())
    sex = sum((el.find("t:sex", NS) is not None and el.find("t:sex", NS).get("value") != "U") for el in persons.values())
    birth = sum(el.find("t:birth", NS) is not None for el in persons.values())
    death = sum(el.find("t:death", NS) is not None for el in persons.values())
    term = sum(el.find("t:persName/t:term", NS) is not None for el in persons.values())
    undated = sum(1 for el in persons.values() for a in el.iterfind("t:affiliation", NS)
                  if a.get("ref") == "#CD" and not a.get("from"))
    pct = lambda k: f"{100 * k / n:.1f}%"
    print(f"persons {n:,}")
    print(f"  Wikidata id {wd:,} ({pct(wd)}); sex {sex:,} ({pct(sex)}); birth {birth:,} ({pct(birth)}); "
          f"death {death:,} ({pct(death)})")
    print(f"  persName as <term> {term}; undated #CD affiliations {undated}")


if __name__ == "__main__":
    main()
