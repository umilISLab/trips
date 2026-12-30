"""Language of a piece of text, for @xml:lang (reviewer 3: tag non-Italian text).

A text of at least 15 word tokens is assigned language L when L's function
words make up at least 20% of its tokens and Italian ones less than 5%;
anything else is Italian. French, English and German are tagged; Latin is
recognised but not tagged, the rule being noisy for it. The same rule is used
by internal-validation/revision/language_blocks.py.
"""
from __future__ import annotations

import re

WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
FW = {
    "it": set("il lo la gli le di che e è non per un una del della dei delle nel nella con si "
              "sono ha al alla da come anche più".split()),
    "fr": set("le la les des du de et est sont pour dans que qui une un au aux ce cette pas par "
              "sur ne il elle nous vous leur".split()),
    "en": set("the of and to is that which this with for are was be by it not have has from as at "
              "an we they would will been their there these".split()),
    "de": set("der die das und ist nicht mit von zu den dem des ein eine auf für sich auch wird".split()),
    "la": set("et in est ad cum non quod sed ut qui quae enim atque etiam ab ex sunt nec esse".split()),
}
TAGGED = ("fr", "en", "de")
MIN_WORDS = 15


def lang(text: str | None) -> str:
    w = [x.lower() for x in WORD.findall(text or "")]
    if len(w) < MIN_WORDS:
        return "it"
    share = {k: sum(x in v for x in w) / len(w) for k, v in FW.items()}
    if share["it"] >= 0.05:
        return "it"
    best = max(("fr", "en", "de", "la"), key=lambda k: share[k])
    return best if share[best] >= 0.20 else "it"
