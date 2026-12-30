"""Reanalyse six malformed multiword tokens in the 1848–2026 Stanza run.

Run from the root with 'python -m convert.repair_mwt --out <new-directory>'.
Write only the six replacement CoNLL-U files to staging. No changes are made
to existing inputs. Split on the printed space and allow Stanza to expand the
second token (an Italian articulated preposition). Keep sentence boundaries,
all other token boundaries and whitespace, then rerun the dependent models.
"""
import argparse
from pathlib import Path

from .annotate import ANA_DIR, build_pipeline, sentence_conllu, space_after_map
from .conllu2tei import parse_conllu

# For these specific surface forms, either the first word was missing, or
# the expansion left only one syntactic word for the contracted preposition.
CASES = {
    "1906-05-10.ana.seg321.1": "attivo all'",
    "1961-02-16.ana.seg754.5": "e nelle",
    "1980-09-11.ana.seg207.3": "urgenza al",
    "1982-05-12.ana.seg720.1": "presto al",
    "1986-04-03.ana.seg948.1": "ed ai",
    "1991-01-10.ana.seg224.2": "— nell'",
}


def boundaries(sent, form):
    """Return each surface token, whether to expand it, and its space-after flag."""
    tokens = []
    matches = 0
    for tok in sent.toks:
        if tok.form == form and len(tok.words) > 1:
            left, right = tok.form.split()
            tokens.extend([(left, False, True), (right, True, not tok.join)])
            matches += 1
        else:
            tokens.append((tok.form, len(tok.words) > 1, not tok.join))
    if matches != 1:
        raise ValueError(f"{sent.sent_id}: expected one occurrence of {form!r}, found {matches}")
    return tokens


def repair(nlp, path, sent_id, form):
    import stanza
    seg = sent_id.rsplit(".", 1)[0]
    sent, = (s for s in parse_conllu(str(path))[seg] if s.sent_id == sent_id)
    tokens = boundaries(sent, form)
    data = path.read_text(encoding="utf-8")
    first = data.index(f"# sent_id = {sent_id}\n")
    end = data.index("\n\n", first) + 1
    original = data[first:end].splitlines()[1].removeprefix("# text = ")
    entries, text = [], ""
    for index, (surface, expand, space) in enumerate(tokens, 1):
        info = {"id": (index,), "text": surface,
                "start_char": len(text), "end_char": len(text) + len(surface)}
        if expand:
            info["misc"] = "MWT=Yes"
        entries.append(info)
        text += surface + (" " if space else "")
    if text.rstrip() != original:
        raise ValueError(f"{sent_id}: token boundaries do not reconstruct the source")
    doc = stanza.Document([entries], text=original)
    result = nlp(doc, processors="mwt,pos,lemma,depparse,ner")
    updated, = result.sentences
    spaces = space_after_map(result)
    spaces[id(updated.tokens[-1])] = tokens[-1][2]
    observed = [(t.text, len(t.words) > 1, spaces[id(t)]) for t in updated.tokens]
    if observed != tokens or updated.text != original:
        raise ValueError(f"{sent_id}: model changed surface forms or spacing")
    block = sentence_conllu(updated, sent_id, spaces)
    position = next(i for i, t in enumerate(sent.toks) if t.form == form)
    print(sent_id, form, "->", [(tok.text, [w.text for w in tok.words])
                                for tok in updated.tokens[position:position + 2]])
    return data[:first] + block + data[end:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ana-dir", type=Path, default=Path(ANA_DIR))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    import torch
    torch.set_num_threads(1)
    nlp = build_pipeline("isdt", "cpu")
    for suffix, form in CASES.items():
        sent_id = "ParlaMint-IT-CD_" + suffix
        relative = Path(suffix[:4]) / (sent_id.split(".", 1)[0] + ".conllu")
        text = repair(nlp, args.ana_dir / relative, sent_id, form)
        dest = args.out / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("x", encoding="utf-8", newline="\n") as out:
            out.write(text)


if __name__ == "__main__":
    main()
