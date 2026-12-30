"""Stage 1 of the linguistic annotation: base TEI -> CoNLL-U (`.conllu`).

Replicates the pipeline ParlaMint-IT declares in its own `.ana` root
`<appInfo>` (`ParlaMint-upstream/Samples/ParlaMint-IT/ParlaMint-IT.ana.xml`):

    app-stanza      Stanza, pretrained model based on the italian-isdt-ud-2.5 treebank
    app-stanza-NER  Stanza with the pretrained NER italian-fbk model

so tokenisation, MWT expansion, lemmatisation, UPOS/XPOS/FEATS, UD dependencies
*and* named entities all come out of **one** pipeline over **one** tokenisation.

This is deliberately *not* the two-stage process of Agnoloni et al. 2022 §5,
where NER came from ItaliaNLP -- and the paper itself is the reason. It used a
second tool only because "the STANZA package did not include a NER model for
the Italian language at the time", and its conclusions (§7) call the result
"too time-consuming and error prone" for "the differences in tokenisation",
resolving: "in order to avoid tokenisation mismatches, we intend to employ the
same pipeline for performing all token-based annotations, with STANZA still
being the best candidate ... since a model has become available in the
meantime, we will first experiment with it". The 5.0 corpus shows they did:
its `<appInfo>` declares Stanza's own `italian-fbk` NER model, not ItaliaNLP.

Only `<seg>` inside `<u>` is annotated -- exactly what the ParlaMint-IT sample
does; `<note>`, `<head>`, `<desc>` stay plain text in the `.ana` file.

Each `<seg>` is handed to Stanza as its own document, so a seg boundary is a
hard sentence boundary and sentence ids can be numbered within the seg, as the
`<segid>.<n>` convention requires.

Output mirrors the corpus tree, one CoNLL-U per component:

    ParlaMint-IT-CD.TEI.ana/YYYY/ParlaMint-IT-CD_YYYY-MM-DD[-N].conllu

with `# newdoc id` = the utterance, `# newpar id` = the seg and `# sent_id` =
`<segid>.<n>`, all already carrying the `.ana` infix that the annotated corpus
uses. Named entities ride in MISC as `NER=<IOB tag>`, the same column layout as
the sample's `.conllu` files.

Usage
-----
    python -m convert.annotate --workers 6         # whole corpus, resumable
    python -m convert.annotate --benchmark 24      # measure throughput, keep nothing
    python -m convert.annotate --limit 100
    python -m convert.annotate --package parlamint # UD_Italian-ParlaMint models

Parallelism is by process, one Stanza pipeline each: torch threads do not help
(a single worker runs at the same rate on 2 or 12 of them, and on MPS), so
`--threads 1 --workers N` is the shape. Memory, not cores, is the ceiling --
see `--recycle`.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass

from lxml import etree

from .common import TEI_NS, XML_ID, CORPUS_PREFIX

TEI_DIR = "ParlaMint-IT-CD.TEI"
ANA_DIR = "ParlaMint-IT-CD.TEI.ana"

# The five stanza processors ParlaMint-IT's <appInfo> implies, plus NER, in one
# pipeline. `pos` emits both UPOS and the ISDT XPOS tagset (S, VA, RD, FS...)
# that the sample puts in @pos.
PROCESSORS = "tokenize,mwt,pos,lemma,depparse,ner"

# `isdt` = the treebank named in ParlaMint-IT's <appInfo>; `parlamint` = the
# UD_Italian-ParlaMint treebank (Alzetta et al. 2024), i.e. the gold-corrected
# ParlaMint-IT annotations themselves.
PACKAGES = {
    "isdt": {"tokenize": "isdt", "mwt": "isdt", "pos": "isdt_charlm",
             "lemma": "isdt_nocharlm", "depparse": "isdt_charlm", "ner": "fbk"},
    "parlamint": {"tokenize": "parlamint", "mwt": "parlamint",
                  "pos": "parlamint_charlm", "lemma": "parlamint_nocharlm",
                  "depparse": "parlamint_charlm", "ner": "fbk"},
    "combined": {"ner": "fbk"},
}

# Stanza's tokenizer holds a whole document in memory and the parser batches by
# sentence; an OCR page that never got a full stop can be pathologically long.
# Segs above this are split on the last space before the limit -- rare enough
# to be worth a warning, cheap enough to be worth the guard.
MAX_SEG_CHARS = 20_000

# Characters handed to `bulk_process` at once. Stanza keeps every document of
# a call fully materialised, and segs range from a few words to thousands, so
# the batch is measured in characters rather than segs: it is the text volume,
# not the seg count, that sets the footprint. ~100k chars is about 15k words,
# i.e. a small sitting's worth in flight per worker. Costs nothing in
# throughput -- Stanza re-batches internally anyway.
BULK_BATCH_CHARS = 100_000

# Components between full progress lines in the log.
LOG_EVERY = 25


# ---------------------------------------------------------------------------
# Reading the base corpus
# ---------------------------------------------------------------------------

@dataclass
class Seg:
    u_id: str      # xml:id of the containing <u>, with the .ana infix
    seg_id: str    # xml:id of the <seg>, with the .ana infix
    text: str


def ana_id(xml_id: str) -> str:
    """`ParlaMint-IT-CD_1866-01-22.seg7` -> `ParlaMint-IT-CD_1866-01-22.ana.seg7`.

    The annotated corpus inserts `.ana` after the component id in every
    xml:id (see the ParlaMint-IT sample), so that the base and analysed
    documents never share an identifier.
    """
    comp, _, local = xml_id.partition(".")
    return f"{comp}.ana.{local}" if local else f"{comp}.ana"


def read_segs(path: str) -> list[Seg]:
    """Every <seg> inside a <u>, in document order, as Stanza input."""
    out: list[Seg] = []
    tree = etree.parse(path)
    for u in tree.iter(f"{{{TEI_NS}}}u"):
        u_id = u.get(XML_ID)
        for seg in u.iter(f"{{{TEI_NS}}}seg"):
            text = " ".join("".join(seg.itertext()).split())
            if not text:
                continue
            out.append(Seg(ana_id(u_id), ana_id(seg.get(XML_ID)), text))
    return out


def batches(segs: list[Seg], max_chars: int):
    """Consecutive runs of segs, each at most `max_chars` long in total.

    A seg longer than the limit on its own still forms one batch -- splitting
    it here would break the `newpar` it belongs to.
    """
    cur, size = [], 0
    for seg in segs:
        if cur and size + len(seg.text) > max_chars:
            yield cur
            cur, size = [], 0
        cur.append(seg)
        size += len(seg.text)
    if cur:
        yield cur


def chunk_text(text: str) -> list[str]:
    """Split an over-long seg on whitespace; normally a one-element list."""
    if len(text) <= MAX_SEG_CHARS:
        return [text]
    parts, rest = [], text
    while len(rest) > MAX_SEG_CHARS:
        cut = rest.rfind(" ", 0, MAX_SEG_CHARS)
        if cut <= 0:
            cut = MAX_SEG_CHARS
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


# ---------------------------------------------------------------------------
# CoNLL-U serialisation
# ---------------------------------------------------------------------------

def iob2(tag: str | None) -> str:
    """BIOES (what Stanza's NER emits) -> IOB2 (what ParlaMint's CoNLL-U uses).

    `S-PER` is a one-token entity, so it opens one: `B-PER`. `E-PER` is the
    last token of a longer one, which in IOB2 is just a continuation: `I-PER`.
    The `<name>` automaton of the TEI stage only ever needs B/I/O.
    """
    if not tag or tag == "O":
        return "O"
    pre, _, kind = tag.partition("-")
    if pre == "S":
        return f"B-{kind}"
    if pre == "E":
        return f"I-{kind}"
    return tag


def _misc(ner: str | None, space_after: bool) -> str:
    """MISC column, in the sample's field order: `NER=O|SpaceAfter=No`."""
    fields = [f"NER={iob2(ner)}"]
    if not space_after:
        fields.append("SpaceAfter=No")
    return "|".join(fields)


def space_after_map(doc) -> dict[int, bool]:
    """Whether whitespace follows each token, keyed by `id(token)`.

    Stanza leaves `token.misc` empty and exposes offsets into the seg text
    instead, so the flag has to be derived: a token is followed by no space
    when the next token starts exactly where it ended. The comparison has to
    run across sentence boundaries, hence one pass over the whole document.
    """
    toks = [t for s in doc.sentences for t in s.tokens]
    out = {}
    for cur, nxt in zip(toks, toks[1:]):
        out[id(cur)] = not (cur.end_char is not None
                            and nxt.start_char == cur.end_char)
    if toks:
        out[id(toks[-1])] = True   # end of seg: nothing follows to abut
    return out


def sentence_conllu(sent, sent_id: str, spaces: dict[int, bool]) -> str:
    """One CoNLL-U sentence block.

    Multiword tokens are written the way the ParlaMint-IT sample's `.conllu`
    does: a `n-m` range line carrying the surface form and the NER tag, then
    one line per syntactic word with `_` in MISC.
    """
    lines = [f"# sent_id = {sent_id}", f"# text = {sent.text}"]
    for token in sent.tokens:
        words = token.words
        space_after = spaces.get(id(token), True)
        if len(words) > 1:
            lo, hi = words[0].id, words[-1].id
            lines.append("\t".join([
                f"{lo}-{hi}", token.text, "_", "_", "_", "_", "_", "_", "_",
                _misc(token.ner, space_after)]))
            for w in words:
                lines.append("\t".join([
                    str(w.id), w.text, w.lemma or "_", w.upos or "_",
                    w.xpos or "_", w.feats or "_",
                    str(w.head), w.deprel or "_", "_", "_"]))
        else:
            w = words[0]
            lines.append("\t".join([
                str(w.id), w.text, w.lemma or "_", w.upos or "_",
                w.xpos or "_", w.feats or "_",
                str(w.head), w.deprel or "_", "_",
                _misc(token.ner, space_after)]))
    return "\n".join(lines) + "\n"


def seg_conllu(seg: Seg, doc, emit_newdoc: bool) -> str:
    """One seg's CoNLL-U: `newdoc`/`newpar` headers, then its sentences.

    Sentence numbering restarts per seg, which is what the `<segid>.<n>`
    convention needs.
    """
    out = [f"# newdoc id = {seg.u_id}\n"] if emit_newdoc else []
    out.append(f"# newpar id = {seg.seg_id}\n")
    out.append("# lang = it\n")
    spaces = space_after_map(doc)
    for i, sent in enumerate(doc.sentences, 1):
        out.append(sentence_conllu(sent, f"{seg.seg_id}.{i}", spaces))
        out.append("\n")
    return "".join(out)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def build_pipeline(package: str, device: str, batch: dict | None = None):
    """The pipeline, optionally with per-processor batch sizes.

    Stanza's batch sizes are NOT in the same unit per processor -- `pos` and
    `depparse` count **tokens** (default 5000), `lemma` counts **words**
    (default 50) and `ner` counts **sentences** (default 32). One number for
    all four is therefore not a knob but a bug: `ner_batch_size=1000` means a
    thousand sentences in one forward pass, which on this corpus took a single
    worker past 15 GB. `batch` must be an explicit per-processor mapping.
    """
    import stanza
    kwargs: dict = dict(lang="it", processors=PROCESSORS, package=PACKAGES[package],
                        download_method=None, logging_level="ERROR")
    if device != "auto":
        kwargs["device"] = device
    for proc, size in (batch or {}).items():
        kwargs[f"{proc}_batch_size"] = size
    return stanza.Pipeline(**kwargs)


def annotate_component(nlp, path: str) -> tuple[str, int]:
    """Return (CoNLL-U text, token count) for one base component.

    Serialised batch by batch and the parsed documents dropped straight after:
    a Stanza `Document` costs far more than the CoNLL-U text it turns into
    (every token and word is a Python object), so keeping a whole sitting's
    worth in memory is what makes the pipeline memory-bound rather than
    CPU-bound once several workers run at once.
    """
    import stanza

    segs = read_segs(path)
    if not segs:
        return "", 0

    out: list[str] = []
    ntok = 0
    last_u = None
    for batch in batches(segs, BULK_BATCH_CHARS):
        # An over-long seg becomes several Stanza documents; remember how many
        # so the sentences can be folded back under one `newpar`.
        inputs, spans = [], []
        for seg in batch:
            parts = chunk_text(seg.text)
            spans.append(len(parts))
            inputs += [stanza.Document([], text=p) for p in parts]

        done = nlp.bulk_process(inputs)

        i = 0
        for seg, n in zip(batch, spans):
            doc = done[i]
            for extra in done[i + 1:i + n]:
                doc.sentences.extend(extra.sentences)
            i += n
            ntok += sum(len(s.tokens) for s in doc.sentences)
            out.append(seg_conllu(seg, doc, seg.u_id != last_u))
            last_u = seg.u_id
        del done, inputs
    return "".join(out), ntok


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def list_components(tei_dir: str) -> list[str]:
    out = []
    for d in sorted(os.listdir(tei_dir)):
        p = os.path.join(tei_dir, d)
        if not os.path.isdir(p):
            continue
        out += [os.path.join(p, f) for f in sorted(os.listdir(p))
                if f.startswith(CORPUS_PREFIX + "_") and f.endswith(".xml")]
    return out


def out_path(src: str, tei_dir: str, ana_dir: str) -> str:
    rel = os.path.relpath(src, tei_dir)
    return os.path.join(ana_dir, rel[:-len(".xml")] + ".conllu")


_WORKER = {}


def _init_worker(package, device, batch, threads):
    import torch
    torch.set_num_threads(threads)
    _WORKER["nlp"] = build_pipeline(package, device, batch)


def _run_one(job):
    src, dst = job
    t0 = time.time()
    try:
        conllu, ntok = annotate_component(_WORKER["nlp"], src)
    except Exception as exc:            # keep the run going; report at the end
        return (src, 0, time.time() - t0, f"{type(exc).__name__}: {exc}")
    if dst:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        # Write-then-rename: the run takes days, and a component killed
        # mid-write would otherwise leave a truncated file that the resume
        # logic counts as done.
        tmp = dst + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(conllu)
        os.replace(tmp, dst)
    return (src, ntok, time.time() - t0, None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tei-dir", default=TEI_DIR)
    ap.add_argument("--ana-dir", default=ANA_DIR)
    ap.add_argument("--package", default="isdt", choices=sorted(PACKAGES),
                    help="Stanza model package (default: isdt, as ParlaMint-IT)")
    ap.add_argument("--device", default="cpu", choices=["cpu", "mps", "cuda", "auto"])
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--threads", type=int, default=2,
                    help="torch threads per worker (workers*threads <= cores)")
    ap.add_argument("--recycle", type=int, default=2, metavar="N",
                    help="retire each worker after N components to release its "
                         "memory back to the OS (0 = never). The default is the "
                         "value the throughput figure was measured at; raising "
                         "it lets a worker's resident set climb past 8 GB.")
    ap.add_argument("--batch", metavar="PROC=N", nargs="*", default=None,
                    help="Stanza batch sizes, e.g. pos=2000 depparse=2000 ner=16 "
                         "(units differ per processor: tokens for pos/depparse, "
                         "words for lemma, sentences for ner)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--files", nargs="*", help="component basenames to do")
    ap.add_argument("--benchmark", type=int, metavar="N",
                    help="time N components spread over the corpus, write nothing")
    ap.add_argument("--redo", action="store_true", help="re-annotate existing outputs")
    args = ap.parse_args(argv)

    batch = {k: int(v) for k, v in
             (s.split("=", 1) for s in (args.batch or []))}

    srcs = list_components(args.tei_dir)
    if args.files:
        want = {f if f.endswith(".xml") else f + ".xml" for f in args.files}
        srcs = [s for s in srcs if os.path.basename(s) in want]
        # Loud about names that matched nothing: a date with two sittings is
        # `..._1902-12-20-1.xml`, so the bare date silently selects nothing.
        missing = want - {os.path.basename(s) for s in srcs}
        for m in sorted(missing):
            print(f"WARNING: no such component: {m}", file=sys.stderr)

    if args.benchmark:
        # Even stride, so the sample spans 1848-1948 rather than one decade.
        step = max(1, len(srcs) // args.benchmark)
        srcs = srcs[::step][:args.benchmark]
        jobs = [(s, None) for s in srcs]
    else:
        if args.limit:
            srcs = srcs[:args.limit]
        jobs = [(s, out_path(s, args.tei_dir, args.ana_dir)) for s in srcs]
        if not args.redo:
            jobs = [(s, d) for s, d in jobs if not os.path.exists(d)]
        # Biggest first. Components differ 30-fold in size (median 20k words,
        # max 139k), so leaving a big one for the end would idle every worker
        # but the one still on it.
        jobs.sort(key=lambda j: -os.path.getsize(j[0]))

    print(f"{len(jobs)} components | package={args.package} device={args.device} "
          f"workers={args.workers} threads={args.threads}", file=sys.stderr)
    if not jobs:
        return 0

    t0 = time.time()
    total_tok = 0
    errors = []
    sizes = {s: os.path.getsize(s) for s, _ in jobs}
    total_b = sum(sizes.values())
    done_b = 0
    # One full line every LOG_EVERY components, so `tail -f` is useful and the
    # log stays readable; the rest of the time the line is rewritten in place.
    if args.workers > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        # `maxtasksperchild` is the memory control that actually works here.
        # A worker's resident set grows steadily with the text it has been
        # through -- not in per-batch peaks, so capping Stanza's batch sizes
        # only slows the climb -- until macOS starts killing and silently
        # respawning workers, which is far more expensive than retiring them
        # on our own terms. Reloading the models costs a few seconds against
        # the minutes a component takes.
        with ctx.Pool(args.workers, initializer=_init_worker,
                      initargs=(args.package, args.device, batch,
                                args.threads),
                      maxtasksperchild=args.recycle or None) as pool:
            for i, (src, ntok, _dt, err) in enumerate(
                    pool.imap_unordered(_run_one, jobs, chunksize=1), 1):
                total_tok += ntok
                done_b += sizes[src]
                if err:
                    errors.append((src, err))
                    # Immediately, not only in the summary: a run takes days,
                    # and a fault that starts on day one must not stay
                    # invisible until the end.
                    print(f"\nERROR {os.path.basename(src)}: {err}",
                          file=sys.stderr, flush=True)
                _report(i, len(jobs), done_b, total_b, total_tok, t0,
                        newline=(i % LOG_EVERY == 0 or i == len(jobs)))
    else:
        _init_worker(args.package, args.device, batch, args.threads)
        for i, job in enumerate(jobs, 1):
            src, ntok, _dt, err = _run_one(job)
            total_tok += ntok
            done_b += sizes[src]
            if err:
                errors.append((src, err))
                print(f"\nERROR {os.path.basename(src)}: {err}",
                      file=sys.stderr, flush=True)
            _report(i, len(jobs), done_b, total_b, total_tok, t0,
                    newline=(i % LOG_EVERY == 0 or i == len(jobs)))

    elapsed = time.time() - t0
    print(f"\n{total_tok:,} tokens in {elapsed:,.0f}s "
          f"= {total_tok / max(elapsed, 1e-9):,.0f} tok/s", file=sys.stderr)
    for src, err in errors:
        print(f"ERROR {os.path.basename(src)}: {err}", file=sys.stderr)
    return 1 if errors else 0


def _report(i, n, done_b, total_b, total_tok, t0, newline=False):
    """Progress line, weighted by input bytes rather than by component count.

    Counting components would be badly wrong here: the driver dispatches the
    largest components first, so the early completions are the most expensive
    in the corpus and extrapolating from them projects the whole run at the
    biggest sitting's cost. (It also divides by `i` while `workers` components
    are in flight, inflating the per-component cost by roughly that factor.)
    Input bytes track the actual work and are known up front.

    `newline` ends the line instead of returning the carriage, so a long run
    leaves a readable log rather than one multi-megabyte line.
    """
    el = time.time() - t0
    rate = total_tok / max(el, 1e-9)
    frac = done_b / total_b if total_b else 0.0
    eta = el * (1 - frac) / frac if frac > 0 else 0.0
    print(f"\r{i}/{n}  {frac * 100:5.1f}%  {total_tok:,} tok  {rate:,.0f} tok/s  "
          f"elapsed {el / 3600:.1f}h  eta {eta / 3600:.1f}h   ",
          end="\n" if newline else "", file=sys.stderr, flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
