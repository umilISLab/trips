"""Generate the corpus-specific *assembly* taxonomy (political eras).

Guidelines 4.2.4 lists ParlaMint-taxonomy-subcorpus.xml among the five
ParlaMint-*wide* files, so redefining it is a violation; corpus-specific
taxonomy ids must start with the corpus code plus a hyphen. The shared
reference/covid/war taxonomy is therefore kept verbatim (every component of a
1848-1948 corpus is simply #reference) and our periodisation lives here, as
ParlaMint-IT-CD-taxonomy-assembly.xml with IT-CD- prefixed category ids.
The original note below is kept because the reasoning still holds:
the upstream categories are irrelevant
for a 1848-1948 corpus, with the political entities the corpus actually spans.
"""
from __future__ import annotations

from .common import (E, XML_ID, TEI_NS, SUBCORPUS_LABELS, SUBCORPUS_ORDER,
                     ASSEMBLY_PREFIX, dotted_date, serialize)


def build_assembly_taxonomy(subcorpus_bounds: dict[str, tuple[str, str]], out_path):
    """subcorpus_bounds: {assembly category id: (minYYYYMMDD, maxYYYYMMDD)}.

    The keys arrive already prefixed (`subcorpus_id` produces `IT-CD-...`),
    while `SUBCORPUS_LABELS`/`SUBCORPUS_ORDER` are keyed on the bare era name,
    so the two are bridged here.
    """
    tax = E("taxonomy", xml_lang="mul", nsmap={None: TEI_NS})
    tax.set(XML_ID, "ParlaMint-IT-CD-taxonomy-assembly")
    tax.append(E("desc", E("term", "Assemblies"), xml_lang="en"))
    tax.append(E("desc", E("term", "Assemblee"), xml_lang="it"))
    for bare in SUBCORPUS_ORDER:
        sid = ASSEMBLY_PREFIX + bare
        if sid not in subcorpus_bounds:
            continue
        it_label, en_label = SUBCORPUS_LABELS[bare]
        frm, to = subcorpus_bounds[sid]
        span = f"{dotted_date(frm)} - {dotted_date(to)}"
        cat = E("category")
        cat.set(XML_ID, sid)
        cat.append(E("catDesc", E("term", en_label), f": {span}", xml_lang="en"))
        cat.append(E("catDesc", E("term", it_label), f": {span}", xml_lang="it"))
        tax.append(cat)
    serialize(tax, out_path)
    return tax
