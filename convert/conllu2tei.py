"""Stage 2 of the linguistic annotation: CoNLL-U -> TEI `.ana`.

Follows the encoding of the ParlaMint-IT 5.0 sample
(`ParlaMint-upstream/Samples/ParlaMint-IT/2022/*.ana.xml`), which is what the
`conll-U2TEIXML` application named in its root `<appInfo>` produces:

* `<s>` per sentence, `<w>` per word, `<pc>` for `UPosTag=PUNCT`;
* `@lemma`; `@pos` = **XPOS** (the ISDT tagset: `S`, `VA`, `RD`, `FS`...);
  `@msd` = `UPosTag=<UPOS>` plus the FEATS, pipe-joined;
* `@join="right"` where the CoNLL-U says `SpaceAfter=No`;
* a multiword token becomes an outer `<w>` holding the surface form with one
  empty inner `<w norm="..">` per syntactic word;
* `<name type="PER|LOC|ORG|MISC">` around each entity, driven by the IOB tags
  in the MISC column;
* one `<linkGrp type="UD-SYN" targFunc="head argument">` per sentence, with a
  `<link ana="ud-syn:deprel" target="#head #dependent"/>` per word; the root's
  head is the sentence itself.

The `.ana` component is built by **transforming the base component**, not by
re-deriving it from the JSON: everything but the `<seg>` contents has to stay
byte-for-byte what the base corpus says, and the ids have to correspond. Only
`<seg>` inside `<u>` is annotated, so `<note>`, `<head>` and `<desc>` keep
their plain text, exactly as in the sample.

Usage
-----
    python -m convert.conllu2tei                 # every component with a .conllu
    python -m convert.conllu2tei --files ParlaMint-IT-CD_1866-01-22
    python -m convert.conllu2tei --root          # root .ana + taxonomies (run last)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

from lxml import etree

from .common import (E, TEI_NS, XI_NS, XML_ID, CORPUS_PREFIX, STAMP, clean_xml_text,
                     serialize)
from .annotate import TEI_DIR, ANA_DIR, ana_id
from .component import CONVERTER

ANA_STAMP = "[ParlaMint.ana]"
COUNTS_FILE = "tagcounts.ana.json"

# Taxonomies that only the annotated corpus declares (§7 of the guidelines);
# copied verbatim from upstream, like the ones the base corpus already carries.
ANA_TAXONOMIES = ["ParlaMint-taxonomy-NER.ana.xml",
                  "ParlaMint-taxonomy-UD-SYN.ana.xml"]

UPSTREAM_TAXONOMY_DIR = "ParlaMint-upstream/Samples/ParlaMint-IT"


# ---------------------------------------------------------------------------
# CoNLL-U reading
# ---------------------------------------------------------------------------

@dataclass
class Tok:
    """One CoNLL-U token: a word, or a multiword token with its words."""
    ident: str                 # "7" or "7-8"
    form: str
    ner: str = "O"
    join: bool = False         # SpaceAfter=No
    words: list = field(default_factory=list)   # [(id, form, lemma, upos, xpos, feats, head, deprel)]


@dataclass
class Sent:
    sent_id: str
    toks: list[Tok] = field(default_factory=list)


def parse_conllu(path: str) -> dict[str, list[Sent]]:
    """seg xml:id -> its sentences, in order."""
    by_seg: dict[str, list[Sent]] = {}
    seg = None
    sent = None
    pending: Tok | None = None       # open multiword token awaiting its words
    remaining = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith("#"):
                key, _, val = line[1:].partition("=")
                key, val = key.strip(), val.strip()
                if key == "newpar id":
                    seg = val
                    by_seg.setdefault(seg, [])
                elif key == "sent_id":
                    sent = Sent(val)
                    by_seg[seg].append(sent)
                continue
            if not line.strip():
                continue
            f = line.split("\t")
            ident, form, lemma, upos, xpos, feats, head, deprel = f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7]
            misc = f[9]
            if "-" in ident:
                lo, hi = (int(x) for x in ident.split("-"))
                pending = Tok(ident, form, _ner(misc), "SpaceAfter=No" in misc)
                remaining = hi - lo + 1
                sent.toks.append(pending)
                continue
            word = (ident, form, lemma, upos, xpos, feats, head, deprel)
            if remaining:
                pending.words.append(word)
                remaining -= 1
                if not remaining:
                    pending = None
            else:
                sent.toks.append(Tok(ident, form, _ner(misc),
                                     "SpaceAfter=No" in misc, [word]))
    return by_seg


def _ner(misc: str) -> str:
    for field_ in misc.split("|"):
        if field_.startswith("NER="):
            return field_[4:]
    return "O"


# ---------------------------------------------------------------------------
# Sentence -> TEI
# ---------------------------------------------------------------------------

def _msd(upos: str, feats: str) -> str:
    """`UPosTag=NOUN|Gender=Fem|Number=Sing` -- UPOS first, then FEATS."""
    return f"UPosTag={upos}" if feats in ("_", "") else f"UPosTag={upos}|{feats}"


def _lemma(value: str) -> str | None:
    """TEI permits internal spaces but no outer whitespace in a lemma."""
    value = value.strip()
    return value if value and value != "_" else None


def _token(parent, tag, ident, text=None, **attrs):
    """Create each token in its final XML document, preserving namespaced IDs."""
    atts = {XML_ID: ident}
    atts.update((k, v) for k, v in attrs.items() if v is not None)
    el = etree.SubElement(parent, f"{{{TEI_NS}}}{tag}", atts)
    if text is not None:
        el.text = clean_xml_text(text)
    return el


def _word_el(parent, sent_id: str, word, join: bool):
    """Append a single-word token as `<w>` (or `<pc>` for PUNCT).

    Usually one element, but Stanza occasionally emits a token whose form
    contains a space -- two words glued together by the tokeniser on OCR'd
    text (`sua illustre`, `strada provinciale`, `— Ricasoli`): 77 of them in
    260.9M tokens. TEI forbids that outright: the schema types `<w>`/`<pc>`
    content as `non-empty.string`, i.e. `\\S+`. So the form is split on
    whitespace and emitted as siblings.

    The first piece keeps the token's `xml:id` and therefore stays the target
    of the sentence's `<link>`s; the rest get a further id level (`.1`, `.2`)
    that cannot collide with any real token id, and repeat the annotation,
    since `@msd` is required on every token. `@join` belongs to the last
    piece only, so re-joining the tokens reproduces the original text
    character for character -- the pieces were separated by exactly the space
    that `@join`'s absence puts back.
    """
    ident, form, lemma, upos, xpos, feats, _head, _deprel = word
    pieces = form.split()
    if not pieces:                       # form was whitespace only; keep as-is
        pieces = [form]

    for n, piece in enumerate(pieces):
        # Attribute order follows the sample: xml:id, lemma, pos, msd, join.
        token_id = f"{sent_id}.{ident}" if n == 0 else f"{sent_id}.{ident}.{n}"
        attrs = {}
        if upos != "PUNCT":
            # The sample gives <pc> no @lemma: for punctuation it would only
            # repeat the form.
            attrs["lemma"] = _lemma(lemma)
        attrs["pos"] = None if xpos == "_" else xpos
        attrs["msd"] = _msd(upos, feats)
        if join and n == len(pieces) - 1:
            attrs["join"] = "right"
        _token(parent, "pc" if upos == "PUNCT" else "w", token_id, piece, **attrs)


def _one_mwt_el(parent, sent_id: str, ident: str, form: str, words, join: bool):
    """One `<w>` holding `form` as text, with an empty inner `<w>` per word."""
    outer = _token(parent, "w", f"{sent_id}.{ident}", form, join="right" if join else None)
    for wid, wform, lemma, upos, xpos, feats, _h, _d in words:
        _token(outer, "w", f"{sent_id}.{wid}", norm=wform,
               lemma=_lemma(lemma),
               pos=None if xpos == "_" else xpos, msd=_msd(upos, feats))


def _mwt_el(parent, sent_id: str, tok: Tok):
    """Multiword token: outer `<w>` with the surface form, empty inner `<w>`s.

    The syntactic words carry their own form in `@norm`, since the element
    itself has to stay empty -- the surface string is already the parent's
    text (`<w>del<w norm="di"/><w norm="il"/></w>`).

    May append several elements in cases like `denuncia dei` (expanding
    to three words) where the tokeniser glued a word onto a genuine multiword
    token. The outer element's text must be `\\S+` like any other token, so the
    surface is split: a leading piece that *is* one of the syntactic words
    verbatim becomes a plain `<w>` of its own, and what remains stays a
    multiword token whose range id shrinks accordingly. Word ids -- the things
    `<link>` targets name -- are untouched either way. Anything this rule
    cannot resolve raises rather than emitting a component that will not
    validate.
    """
    pieces = tok.form.split()
    if len(pieces) == 1:
        return _one_mwt_el(parent, sent_id, tok.ident, tok.form, tok.words, tok.join)

    words = list(tok.words)
    for piece in pieces[:-1]:
        if words and words[0][1] == piece:
            _word_el(parent, sent_id, words.pop(0), join=False)
        else:
            raise RuntimeError(
                f"cannot split multiword token {tok.form!r} at "
                f"{sent_id}.{tok.ident}: piece {piece!r} is not a syntactic word")
    if len(words) < 2:
        # A one-word range would assign the outer and inner w the same ID.
        # This is an invalid expansion, so send it back for re-tokenisation.
        raise RuntimeError(
            f"invalid expansion of {pieces[-1]!r} in {tok.form!r} "
            f"at {sent_id}.{tok.ident}: expected at least 2 remaining words, got {len(words)}")
    lo, hi = words[0][0], words[-1][0]
    _one_mwt_el(parent, sent_id, f"{lo}-{hi}", pieces[-1], words, tok.join)


def sentence_el(sent: Sent, parent=None):
    """`<s>` with its tokens, `<name>` wrappers and the UD-SYN `<linkGrp>`."""
    s = (E("s", xml_id=sent.sent_id) if parent is None else
         etree.SubElement(parent, f"{{{TEI_NS}}}s", {XML_ID: sent.sent_id}))
    open_name = None            # the <name> currently being filled, if any

    for tok in sent.toks:
        # Two-state IOB automaton: B- opens a new <name>, I- continues the
        # open one (and opens one if the tagger emitted I- without B-), O and
        # any type change close it.
        tag, _, kind = tok.ner.partition("-")
        if tag == "B" or (tag == "I" and (open_name is None or open_name.get("type") != kind)):
            open_name = etree.SubElement(s, f"{{{TEI_NS}}}name", type=kind)
        elif tag != "I":
            open_name = None
        target = open_name if open_name is not None else s
        if len(tok.words) > 1:
            _mwt_el(target, sent.sent_id, tok)
        else:
            _word_el(target, sent.sent_id, tok.words[0], tok.join)

    lg = etree.SubElement(s, f"{{{TEI_NS}}}linkGrp", targFunc="head argument", type="UD-SYN")
    for tok in sent.toks:
        for ident, _f, _l, _u, _x, _ft, head, deprel in tok.words:
            # head 0 is the root, whose "head" in ParlaMint is the sentence.
            target = sent.sent_id if head == "0" else f"{sent.sent_id}.{head}"
            etree.SubElement(lg, f"{{{TEI_NS}}}link", ana=f"ud-syn:{deprel.replace(':', '_')}",
                             target=f"#{target} #{sent.sent_id}.{ident}")
    return s


# ---------------------------------------------------------------------------
# Component transformation
# ---------------------------------------------------------------------------

def _retitle(el):
    """`... [ParlaMint]` -> `... [ParlaMint.ana]` in a main title."""
    if el.text and el.text.endswith(STAMP):
        el.text = el.text[:-len(STAMP)] + ANA_STAMP


def _add_annotation_resp(root):
    """Add the respStmt for the linguistic layer, as ParlaMint-IT's .ana does.

    It goes immediately after the last existing `<respStmt>`, not at the end of
    the `<titleStmt>`: the schema fixes the order of that element's children
    and `<funder>` already follows them.
    """
    ts = root.find(f".//{{{TEI_NS}}}titleStmt")
    resp = E("respStmt",
             E("persName", CONVERTER[0], ref=CONVERTER[1]),
             E("resp", "Annotazione linguistica automatica e riconoscimento "
                       "delle entità nominate", xml_lang="it"),
             E("resp", "Automatic linguistic annotation and named-entity "
                       "recognition", xml_lang="en"))
    existing = ts.findall(f"{{{TEI_NS}}}respStmt")
    if existing:
        existing[-1].addnext(resp)
    else:
        ts.append(resp)


def _flatten_ws(s_el):
    """Put every `<w>`/`<pc>` on its own line and nothing inside a token.

    `etree.indent` would nest the ~37M word elements ever deeper and inflate
    the corpus for no gain; the sample writes them flush left. Inside a
    multiword `<w>` there must be no whitespace at all -- the surface form is
    the element's text and a stray newline would end up in the token.
    """
    s_el.text = "\n"
    for child in s_el:
        child.tail = "\n"
        if child.tag == f"{{{TEI_NS}}}name":
            child.text = "\n"
            for w in child:
                w.tail = "\n"
                _seal(w)
        else:
            _seal(child)
        if child.tag == f"{{{TEI_NS}}}linkGrp":
            child.text = "\n"
            for link in child:
                link.tail = "\n"


def _seal(w_el):
    for inner in w_el:
        inner.tail = None


def assert_ids(root, path):
    """Every generated element must carry the xml:id its `<link>`s reference.

    Not paranoia: a full run once produced 8,800 components in which `<s>`,
    `<w>` and `<pc>` came out with no `xml:id` at all while the `<linkGrp>`
    targets still named those ids, leaving every dependency link dangling.
    Re-running the identical code on the identical input reproduced none of it,
    so the cause is still unexplained -- which is exactly why the invariant is
    checked here, at the point of writing, instead of being assumed. RNG
    validation cannot catch it (`@target` is just a string to the schema), so
    without this the corpus would have looked clean.

    Raising leaves no file behind, so the component is simply redone on the
    next run rather than silently persisting in a broken state.
    """
    missing = 0
    for s in root.iter(f"{{{TEI_NS}}}s"):
        if not s.get(XML_ID):
            missing += 1
        for tok in s.iter(f"{{{TEI_NS}}}w", f"{{{TEI_NS}}}pc"):
            if not tok.get(XML_ID):
                missing += 1
    if missing:
        raise RuntimeError(
            f"{os.path.basename(path)}: {missing:,} annotation elements "
            f"without xml:id -- refusing to write")


def tag_counts(root) -> Counter:
    """`tagUsage` over the data part only (`TEI/text`), as §4.2.3 requires."""
    counts = Counter()
    for text in root.iter(f"{{{TEI_NS}}}text"):
        for el in text.iter():
            if isinstance(el.tag, str):
                counts[etree.QName(el).localname] += 1
    return counts


def build_component(base_path: str, conllu_path: str, out_path: str) -> Counter:
    by_seg = parse_conllu(conllu_path)
    tree = etree.parse(base_path)
    root = tree.getroot()

    root.set(XML_ID, ana_id(root.get(XML_ID)))
    for el in root.iter():
        if isinstance(el.tag, str) and el.get(XML_ID) and el is not root:
            el.set(XML_ID, ana_id(el.get(XML_ID)))
    for title in root.iter(f"{{{TEI_NS}}}title"):
        if title.get("type") == "main":
            _retitle(title)
    _add_annotation_resp(root)

    for u in root.iter(f"{{{TEI_NS}}}u"):
        for seg in u.iter(f"{{{TEI_NS}}}seg"):
            sents = by_seg.get(seg.get(XML_ID))
            if not sents:
                continue
            seg.text = None
            for sent in sents:
                sentence_el(sent, seg)

    assert_ids(root, out_path)
    counts = tag_counts(root)
    for td in root.iter(f"{{{TEI_NS}}}tagsDecl"):
        ns = td.find(f"{{{TEI_NS}}}namespace")
        for old in list(ns):
            ns.remove(old)
        for gi in sorted(counts):
            ns.append(E("tagUsage", gi=gi, occurs=str(counts[gi])))

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    etree.indent(root, space="   ")
    for s in root.iter(f"{{{TEI_NS}}}s"):
        _flatten_ws(s)
    tmp = out_path + ".part"          # write-then-rename, as in annotate.py
    with open(tmp, "wb") as fh:
        fh.write(etree.tostring(tree, xml_declaration=True, encoding="UTF-8",
                                pretty_print=True))
    os.replace(tmp, out_path)
    return counts


# ---------------------------------------------------------------------------
# Corpus root
# ---------------------------------------------------------------------------

UD_SYN_PREFIX_IT = ("Gli URI privati con questo prefisso puntano a elementi che "
                    "ne indicano il nome. In questo documento sono dei semplici "
                    "riferimenti locali alle categorie della tassonomia UD-SYN "
                    "contenute nel root TEI header del corpus")
UD_SYN_PREFIX_EN = ("Private URIs with this prefix point to elements giving their "
                    "name. In this document they are simply local references into "
                    "the UD-SYN taxonomy categories in the corpus root TEI header.")

STANZA_URL = "https://stanfordnlp.github.io/stanza/index.html"


def _app_info(package: str, stanza_version: str):
    """The `<appInfo>` naming the tools, as ParlaMint-IT's root .ana does."""
    treebank = {"isdt": "italian-isdt", "parlamint": "italian-parlamint",
                "combined": "italian-combined"}[package]
    ai = E("appInfo")
    ai.append(E("application",
                E("label", "Stanza"),
                E("desc",
                  E("ref", "Stanza", target=STANZA_URL),
                  ": a jointly trained neural tagger, lemmatizer and dependency "
                  f"parser. Pretrained model based on the {treebank} treebank",
                  xml_lang="en"),
                version=stanza_version, ident="app-stanza"))
    ai.append(E("application",
                E("label", "Stanza NER"),
                E("desc",
                  E("ref", "Stanza", target=STANZA_URL),
                  " with the pretrained NER italian-fbk model (",
                  E("ref", "https://stanfordnlp.github.io/stanza/ner_models.html",
                    target="https://stanfordnlp.github.io/stanza/ner_models.html"),
                  ")", xml_lang="en"),
                version=stanza_version, ident="app-stanza-NER"))
    ai.append(E("application",
                E("label", "CoNLL-U 2 TEI XML"),
                E("desc", "convert.conllu2tei: converter from CoNLL-U to the "
                          "ParlaMint TEI .ana encoding", xml_lang="en"),
                version="1", ident="conll-U2TEIXML"))
    return ai


def build_root(tei_dir: str, ana_dir: str, package: str, stanza_version: str):
    src = os.path.join(tei_dir, f"{CORPUS_PREFIX}.xml")
    tree = etree.parse(src)
    root = tree.getroot()

    root.set(XML_ID, f"{CORPUS_PREFIX}.ana")
    for title in root.iter(f"{{{TEI_NS}}}title"):
        if title.get("type") == "main":
            _retitle(title)
    _add_annotation_resp(root)

    # XIncludes: components gain the .ana infix; listPerson/listOrg and the
    # shared taxonomies stay as they are.
    for inc in root.iter(f"{{{XI_NS}}}include"):
        href = inc.get("href")
        if os.path.basename(href).startswith(CORPUS_PREFIX + "_"):
            inc.set("href", href[:-len(".xml")] + ".ana.xml")

    classdecl = root.find(f".//{{{TEI_NS}}}classDecl")
    for name in ANA_TAXONOMIES:
        inc = etree.SubElement(classdecl, f"{{{XI_NS}}}include")
        inc.set("href", name)

    lpd = root.find(f".//{{{TEI_NS}}}listPrefixDef")
    if lpd is None:
        enc = root.find(f".//{{{TEI_NS}}}encodingDesc")
        lpd = E("listPrefixDef")
        enc.append(lpd)
    lpd.insert(0, E("prefixDef",
                    E("p", UD_SYN_PREFIX_IT, xml_lang="it"),
                    E("p", UD_SYN_PREFIX_EN, xml_lang="en"),
                    ident="ud-syn", matchPattern="(.+)", replacementPattern="#$1"))

    root.find(f".//{{{TEI_NS}}}encodingDesc").append(
        _app_info(package, stanza_version))

    # tagsDecl: the sum over the annotated components.
    counts_path = os.path.join(ana_dir, COUNTS_FILE)
    with open(counts_path, encoding="utf-8") as fh:
        per_file = json.load(fh)
    total = Counter()
    for c in per_file.values():
        total.update(c)
    ns = root.find(f".//{{{TEI_NS}}}tagsDecl/{{{TEI_NS}}}namespace")
    for old in list(ns):
        ns.remove(old)
    for gi in sorted(total):
        ns.append(E("tagUsage", gi=gi, occurs=str(total[gi])))

    serialize(tree, os.path.join(ana_dir, f"{CORPUS_PREFIX}.ana.xml"))

    for name in ANA_TAXONOMIES:
        srcp = os.path.join(UPSTREAM_TAXONOMY_DIR, name)
        with open(srcp, "rb") as fh, open(os.path.join(ana_dir, name), "wb") as out:
            out.write(fh.read())

    # The annotated corpus is a *separate distribution directory* from the base
    # one (upstream's parlamint2distro.pl finalises `XX.TEI` and `XX.TEI.ana`
    # independently; only the samples put them in one folder). Its root
    # therefore has to resolve entirely within itself, so every non-component
    # file it XIncludes -- listPerson, listOrg, the shared taxonomies -- needs
    # a copy here. Without this the root's XIncludes dangle and Saxon reports
    # "I/O error" on the missing taxonomy.
    copied = 0
    for inc in root.iter(f"{{{XI_NS}}}include"):
        href = inc.get("href")
        if os.path.basename(href).startswith(CORPUS_PREFIX + "_"):
            continue                       # a component, lives in this tree
        dst = os.path.join(ana_dir, href)
        if os.path.exists(dst):
            continue
        srcp = os.path.join(tei_dir, href)
        if os.path.exists(srcp):
            with open(srcp, "rb") as fh, open(dst, "wb") as out:
                out.write(fh.read())
            copied += 1
    print(f"root .ana + {len(ANA_TAXONOMIES)} .ana taxonomies "
          f"+ {copied} shared file(s) -> {ana_dir}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def _run_one(job):
    base, conllu, out = job
    try:
        return os.path.basename(out), dict(build_component(base, conllu, out)), None
    except Exception as exc:        # report and carry on; nothing was written
        return os.path.basename(out), None, f"{type(exc).__name__}: {exc}"


def _batches(jobs, workers):
    """Bound the lifetime of each XML worker and checkpoint between pools."""
    size = workers * 64
    for start in range(0, len(jobs), size):
        with ProcessPoolExecutor(max_workers=workers) as pool:
            yield pool.map(_run_one, jobs[start:start + size], chunksize=2)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tei-dir", default=TEI_DIR)
    ap.add_argument("--ana-dir", default=ANA_DIR)
    ap.add_argument("--files", nargs="*")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--root", action="store_true",
                    help="build the corpus root .ana (needs every component done)")
    ap.add_argument("--package", default="isdt")
    ap.add_argument("--stanza-version", default="1.14.0")
    # Keep concurrency modest. Both three and eight long-lived workers have
    # previously produced missing xml:id attributes. Retain the pre-write check.
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--redo", action="store_true", help="rebuild existing .ana.xml")
    args = ap.parse_args(argv)
    if args.workers < 1:
        ap.error("--workers must be at least 1")

    if args.root:
        build_root(args.tei_dir, args.ana_dir, args.package, args.stanza_version)
        return 0

    jobs = []
    for year in sorted(os.listdir(args.ana_dir)):
        d = os.path.join(args.ana_dir, year)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".conllu"):
                continue
            stem = fn[:-len(".conllu")]
            if args.files and stem not in args.files:
                continue
            jobs.append((os.path.join(args.tei_dir, year, stem + ".xml"),
                         os.path.join(d, fn),
                         os.path.join(d, stem + ".ana.xml")))
    if args.limit:
        jobs = jobs[:args.limit]

    counts_path = os.path.join(args.ana_dir, COUNTS_FILE)
    per_file = {}
    if os.path.exists(counts_path):
        with open(counts_path, encoding="utf-8") as fh:
            per_file = json.load(fh)

    if not args.redo:
        # Resumable, but only for components whose tag counts are also on
        # record -- the root's tagsDecl is summed from them, so a file present
        # without its counts still has to be redone.
        jobs = [j for j in jobs
                if not (os.path.exists(j[2]) and os.path.basename(j[2]) in per_file)]

    print(f"{len(jobs)} components", file=sys.stderr)
    if not jobs:
        return 0
    errors = []
    i = 0
    for results in _batches(jobs, args.workers):
        for name, counts, err in results:
            i += 1
            if err:
                errors.append((name, err))
                print(f"\nERROR {name}: {err}", file=sys.stderr, flush=True)
            else:
                per_file[name] = counts
            if i % 50 == 0 or i == len(jobs):
                print(f"\r{i}/{len(jobs)}", end="", file=sys.stderr, flush=True)
        with open(counts_path + ".part", "w", encoding="utf-8") as fh:
            json.dump(per_file, fh)
        os.replace(counts_path + ".part", counts_path)
    print(file=sys.stderr)
    if errors:
        print(f"{len(errors)} component(s) FAILED and were not written; "
              f"re-run to retry them", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
