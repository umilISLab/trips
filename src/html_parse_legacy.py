"""
Parser for the framed reports of legislatures XIII-XIV ("family B").

A sitting is an index (s000.htm), a presidency summary (spres.htm), an optional
vote summary (v000.htm) and section files s010.htm, s020.htm, ... in index
order. The markup is 1990s tag soup (cp1252, unclosed <A NAME> in XIII), so it
is processed as a stream of start-tag / end-tag / text events (stdlib
HTMLParser) instead of a DOM tree.

Speech starts are anchors such as
    <A NAME="Cherchi Salvatore 1 4">SALVATORE CHERCHI, <I>Relatore</I>. text
    <A NAME="Presidente 1 2 1">PRESIDENTE</A>. text
or, unanchored, a paragraph starting with an upper-case name that the caller
confirms (roster lookup), e.g. "<P>GABRIELLA PISTONE, <I>Segretario</I>, legge".
The chair is tracked from "PRESIDENZA DEL [VICE]PRESIDENTE [PROVVISORIO] NAME"
lines, starting from spres.htm.
"""

import hashlib
import re
from html.parser import HTMLParser
from typing import Callable

from .html_parse import (
    ItemBuilder,
    SpeakerInfo,
    clean_text,
    is_note_text,
    make_label,
    rows_to_markdown,
    split_italic,
)

ANCHOR_TITLE = re.compile(r"^S?Titolo\d+", re.I)
ANCHOR_SUSPENSION = re.compile(r"^Sospensione\d+", re.I)
ANCHOR_CHAIR = re.compile(r"^Presidente(\s+\d+)+\s*$", re.I)
ANCHOR_PERSON = re.compile(r"^(?P<name>[^\W\d][\w'’`.\- ]*?)(\s+\d+)+\s*$")
PRESIDENZA = re.compile(
    r"PRESIDENZA\s+DE(?:L|I|LLA)\s+(?:VICE\s*PRESIDENT[EI]|PRESIDENT[EI])"
    r"(?:\s+PROVVISORI[OA])?\s+(?P<name>[A-ZÀ-ÖØ-Ý'’ .-]+?)\s*(?:\(.*)?$"
)
BOILERPLATE = re.compile(r"^(Resoconto stenografico dell'Assemblea|Seduta n\.\s*\d+)", re.I)
PAGE = re.compile(r"^Pag\.?\s*(\d+)$", re.I)
PROCEDURAL = re.compile(r"^\(?\s*La seduta,?\s+(comincia|termina|sospesa|riprende|è tolta|e' tolta)", re.I)
SPEAKER_PREFIX = re.compile(r"^\s*(?P<name>[A-ZÀ-ÖØ-Ý][A-ZÀ-ÖØ-Ý'’`. -]{2,60}?)\s*[,.:]")
GENERIC_SPEAKER = re.compile(r"^(VOCI|VOCE|UNA VOCE)\b")
NAV_ALTS = {"back", "index", "forward"}
NAV_HREF = re.compile(r"s\d+r\.htm", re.I)
ONLY_DOTS = re.compile(r"^\s*(?:\.\s*){2,}$|^\s*…\s*$")  # stray " ... " leaders in the section files
TERMINATOR = re.compile(r"[.,:]")


def name_tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^\w]+", (text or "").upper()) if t and not t.isdigit()}


def _ends_speaker_name(candidate: str, rest: str, anchor_tokens) -> bool:
    """
    Whether a terminator ('.', ',' or ':') right after `candidate` closes the
    displayed speaker name. Names are upper case and speech text is not, so a
    terminator closes the name when the name already holds every anchor token,
    or when the name is all upper case and the next word is not (this keeps
    initials such as "MARIA G. ROSSI" together).
    """
    if not candidate.strip():
        return False
    if anchor_tokens and anchor_tokens <= name_tokens(candidate):
        return True
    if not re.search(r"[a-zà-ÿ]", candidate):
        next_word = re.match(r"\s*([^\W\d_]+)", rest)
        if next_word is None or not next_word.group(1).isupper():
            return True
        # "NICOLA BONO. E il Governo?" ends the name; "S.M. JUAN CARLOS" does not.
        if len(next_word.group(1)) == 1 and len(name_tokens(candidate)) >= 2:
            return True
    return len(candidate) > 80


SPRES_ROLE = re.compile(
    r"(?:VICE\s*)?PRESIDENT[EI](?:\s+PROVVISORI[OA])?\s+(?P<names>.+?)"
    r"(?=\s+(?:E\s+)?DE(?:L|I|LLA)\s+(?:VICE\s*)?PRESIDENT|$)"
)


def parse_spres_chairs(html: str) -> list[str]:
    """
    Chairs named in spres.htm, in order, e.g.
      'PRESIDENZA DEL PRESIDENTE PROVVISORIO LUCIANO VIOLANTE indi DEL PRESIDENTE
       PROVVISORIO IGNAZIO LA RUSSA E DEL PRESIDENTE LUCIANO VIOLANTE'
      'PRESIDENZA DEL PRESIDENTE LUCIANO VIOLANTE indi DEI VICEPRESIDENTI
       PIERLUIGI PETRINI E CARLO GIOVANARDI'
    The markup varies (names in <B>, or '<B><BR>NAME</CENTER></B>' in 1997), so
    tags are dropped first.
    """
    text = clean_text(re.sub(r"<[^>]+>", " ", html))
    m = re.search(r"PRESIDENZA\s+DE(?:L|I|LLA)\s+(.*)$", text)
    if not m:
        return []
    chairs = []
    for segment in re.split(r"\s+indi\s+", m.group(1)):
        for role in SPRES_ROLE.finditer(segment):
            for name in re.split(r"\s*,\s*|\s+E\s+", role.group("names")):
                name = clean_text(name)
                if name and name.isupper():
                    chairs.append(name)
    return chairs


def parse_index_groups(index_html: str) -> dict[str, str]:
    """'Aprea Valentina (FI) ... <a HREF="s050.htm#Aprea Valentina 5 8">' -> {'APREA VALENTINA': 'FI'}."""
    groups = {}
    # XIV wraps the name in bogus comments (<!O>Aprea Valentina<!/O> (FI)), so only
    # the group and the anchor target are read.
    pattern = re.compile(
        r"\(([^()<>]{1,40})\)\s*\.\.\.\s*<a\s+HREF\s*=\s*\"s\d+[a-z]?\.htm#([^\"]+?)\"",
        flags=re.I,
    )
    for group, target in pattern.findall(index_html):
        target = target.strip()
        if ANCHOR_TITLE.match(target) or ANCHOR_SUSPENSION.match(target) or ANCHOR_CHAIR.match(target):
            continue
        m = ANCHOR_PERSON.match(target)
        if m:
            groups[clean_text(m.group("name")).upper()] = clean_text(group)
    return groups


class LegacySectionParser(HTMLParser):
    """Feeds one section file into a shared ItemBuilder."""

    def __init__(
        self,
        builder: ItemBuilder,
        state: dict,
        file_name: str,
        is_first_file: bool,
        is_known_speaker: Callable[[str], bool],
        tables_only: bool = False,
    ):
        super().__init__(convert_charrefs=True)
        self.b = builder
        self.state = state  # shared across files: chair, groups, stats
        self.file_name = file_name
        self.is_first_file = is_first_file
        self.is_known_speaker = is_known_speaker
        self.tables_only = tables_only

        self.skip_depth = 0
        self.center_depth = 0
        self.italic_depth = 0
        self.table = None  # {"rows": [], "row": None, "cell": None, "nav": bool}
        self.hcap = None  # text of <H3>/<H5>
        self.heading = None  # {"kind": title|susp|center, "buf": [], "saw_center": bool, "level": int}
        self.italic = None  # buffered italic run (note or inline italics)
        self.bold = None  # bold run at paragraph start
        self.bold_depth = 0
        self.label = None  # pending speaker header
        self.para_start = False
        # Early XIII writes notes as "(<I>Applausi</I>)": an italic run right after
        # "(" waits here until the next text shows whether ")" closes it.
        self.paren_italic = None

    # ------------------------------------------------------------------ tags
    def handle_starttag(self, tag, attrs):
        attrs = {k.lower(): (v or "") for k, v in attrs}
        if tag in ("head", "title", "script", "style"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if self.table is not None:
            self._table_tag(tag, attrs)
            return
        if tag == "table":
            self._resolve_label(force=True)
            self.table = {"rows": [], "row": None, "cell": None, "nav": False}
            return
        if tag in ("h3", "h5") and self.hcap is None:
            # Captured even inside a heading: a page break can fall in the middle of a title.
            self.hcap = []
            return
        if tag == "center":
            self.center_depth += 1
            if self.heading is not None and self.heading["kind"] in ("title", "susp") and not self.heading["saw_center"]:
                self.heading["saw_center"] = True
                self.heading["level"] = self.center_depth
            elif self.heading is None and self.label is None and self.hcap is None:
                self.heading = {"kind": "center", "buf": [], "saw_center": True, "level": self.center_depth}
            return
        if tag == "a" and attrs.get("name"):
            self._anchor(attrs["name"].strip())
            return
        if tag == "p":
            self._paragraph_tag()
            return
        if tag == "br":
            if self.hcap is not None:
                self.hcap.append(" ")
            elif self.heading is not None:
                self.heading["buf"].append(" ")
            elif self.label is not None:
                self.label["tokens"].append(("t", " "))
            elif self.italic is not None:
                self.italic.append(" ")
            elif self.bold is not None:
                self.bold.append(" ")
            else:
                self._flush_paren_italic()
                self.b.paragraph_break()
            return
        if tag in ("i", "em"):
            self.italic_depth += 1
            if self.italic_depth == 1 and self.hcap is None and self.heading is None:
                if self.label is not None:
                    self.label["italic"] = []
                elif self.bold is None:
                    self.italic = []
            return
        if tag == "b":
            self.bold_depth += 1
            if (
                self.bold_depth == 1
                and self.para_start
                and self.hcap is None
                and self.heading is None
                and self.label is None
                and self.italic is None
            ):
                self.bold = []
            return

    def handle_endtag(self, tag):
        if tag in ("head", "title", "script", "style"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if self.table is not None:
            if tag == "table":
                self._finish_table()
            else:
                self._table_end(tag)
            return
        if tag in ("h3", "h5") and self.hcap is not None:
            self._finish_hcap()
            return
        if tag == "center":
            if self.heading is not None and self.heading.get("saw_center") and self.center_depth == self.heading["level"]:
                self._finish_heading()
            self.center_depth = max(0, self.center_depth - 1)
            return
        if tag in ("i", "em"):
            if self.italic_depth == 0:
                return
            self.italic_depth -= 1
            if self.italic_depth == 0:
                if self.label is not None and self.label.get("italic") is not None:
                    self.label["tokens"].append(("i", "".join(self.label["italic"])))
                    self.label["italic"] = None
                    self._resolve_label(force=False)
                elif self.italic is not None:
                    text, self.italic = "".join(self.italic), None
                    self._emit_italic(text)
            return
        if tag == "b":
            if self.bold_depth == 0:
                return
            self.bold_depth -= 1
            if self.bold_depth == 0 and self.bold is not None:
                text, self.bold = "".join(self.bold), None
                self._emit_bold(text)
            return

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.table is not None:
            if self.table["cell"] is not None:
                self.table["cell"].append(data)
            return
        if self.hcap is not None:
            self.hcap.append(data)
            return
        if self.heading is not None:
            self.heading["buf"].append(data)
            return
        if self.tables_only:
            return
        if self.label is not None:
            if self.label.get("italic") is not None:
                self.label["italic"].append(data)
            else:
                self.label["tokens"].append(("t", data))
                self._resolve_label(force=False)
            return
        if self.italic is not None:
            self.italic.append(data)
            return
        if self.bold is not None:
            self.bold.append(data)
            return
        if self.paren_italic is not None:
            data = self._flush_paren_italic(data)
            if not data:
                return
        if ONLY_DOTS.match(data):
            return
        page = PAGE.match(data.strip())
        if page and self.para_start:  # hand-edited files: <p align="center">Pag. 3813</p>
            self.b.set_page(int(page.group(1)))
            return
        if self.para_start and data.strip():
            self.para_start = False
            m = SPEAKER_PREFIX.match(data)
            if m:
                name = clean_text(m.group("name")).rstrip(" .")
                if name == "PRESIDENTE" or GENERIC_SPEAKER.match(name) or self.is_known_speaker(name):
                    self._start_label(
                        SpeakerInfo(label="", name=name, is_chair=name == "PRESIDENTE"),
                        anchor_tokens=name_tokens(name),
                    )
                    self.label["tokens"].append(("t", data))
                    self._resolve_label(force=False)
                    return
        self.b.add_text(data)

    def close(self):
        super().close()
        self._flush_paren_italic()
        self._resolve_label(force=True)
        if self.heading is not None:
            self._finish_heading()

    # ------------------------------------------------------------- handlers
    def _paragraph_tag(self):
        self._flush_paren_italic()
        if self.heading is not None:
            if self.heading["kind"] in ("title", "susp") and not self.heading["saw_center"]:
                self._finish_heading()
            else:
                self.heading["buf"].append(" ")
                return
        self._resolve_label(force=True)
        if self.italic is not None:  # unclosed <I> across a paragraph
            text, self.italic = "".join(self.italic), None
            self.italic_depth = 0
            self._emit_italic(text)
        self.b.paragraph_break()
        self.para_start = True

    def _anchor(self, name: str):
        self._flush_paren_italic()
        stats = self.state["stats"]
        if self.heading is not None and self.heading["kind"] in ("title", "susp"):
            self._finish_heading()
        self._resolve_label(force=True)
        if ANCHOR_TITLE.match(name):
            self.b.end_speech()
            self.heading = {"kind": "title", "buf": [], "saw_center": False, "level": None}
        elif ANCHOR_SUSPENSION.match(name):
            self.b.end_speech()
            self.heading = {"kind": "susp", "buf": [], "saw_center": False, "level": None}
        elif ANCHOR_CHAIR.match(name):
            speaker = SpeakerInfo(label="", name="PRESIDENTE", anchor="Presidente", is_chair=True)
            self._start_label(speaker, anchor_tokens={"PRESIDENTE"}, anchor_id=name)
        else:
            m = ANCHOR_PERSON.match(name)
            if m and len(name_tokens(m.group("name"))) >= 2:
                anchor = clean_text(m.group("name"))
                speaker = SpeakerInfo(label="", anchor=anchor, group=self.state["groups"].get(anchor.upper()))
                self._start_label(speaker, anchor_tokens=name_tokens(anchor), anchor_id=name)
            else:
                stats["unknown_anchors"][re.sub(r"[\d ]+$", "", name)] = (
                    stats["unknown_anchors"].get(re.sub(r"[\d ]+$", "", name), 0) + 1
                )

    def _start_label(self, speaker: SpeakerInfo, anchor_tokens, anchor_id: str | None = None):
        self.b.close()
        self.para_start = False
        speaker.intervention_id = f"{self.file_name}#{anchor_id}" if anchor_id else None
        self.label = {"speaker": speaker, "tokens": [], "italic": None, "anchor_tokens": anchor_tokens}

    def _resolve_label(self, force: bool):
        """Splits the pending speaker header 'NAME[, Role]. text' once enough tokens arrived."""
        if self.label is None:
            return
        tokens = self.label["tokens"]
        anchor_tokens = self.label["anchor_tokens"]
        name_buf, name, role, remainder = "", None, None, None
        after_comma = False
        for idx, (kind, s) in enumerate(tokens):
            if name is None:
                if kind == "i":
                    name, remainder = name_buf, tokens[idx:]
                    break
                pos = None
                for m in TERMINATOR.finditer(s):
                    candidate = name_buf + s[: m.start()]
                    if _ends_speaker_name(candidate, s[m.end():], anchor_tokens):
                        pos = m
                        break
                if pos is None:
                    name_buf += s
                    continue
                name = name_buf + s[: pos.start()]
                rest = s[pos.end():]
                if pos.group() in ".:":
                    remainder = [("t", rest)] + tokens[idx + 1:]
                    break
                after_comma = True
                if rest.strip():
                    remainder = [("t", rest)] + tokens[idx + 1:]
                    break
                continue
            # name known, after a comma: optional role in italics
            if kind == "t":
                if not s.strip():
                    continue
                remainder = [("t", s)] + tokens[idx + 1:]
                break
            if role is None and not is_note_text(s) and not self.label["speaker"].is_chair:
                parts = split_italic(s)  # "Re di Spagna (Si leva in piedi)"
                role = clean_text(parts[0][1]).strip(" ,.;:") or None
                if len(parts) > 1:
                    tokens.insert(idx + 1, ("i", parts[1][1]))
                continue
            remainder = tokens[idx:]
            break

        if remainder is None:
            if not force:
                return
            if name is None:
                name = name_buf
            remainder = []
        self._finish_label(name, role if after_comma else None, remainder)

    def _finish_label(self, name: str, role, remainder):
        speaker = self.label["speaker"]
        self.label = None
        name = clean_text(name).upper() or speaker.name or (speaker.anchor or "").upper()
        speaker.name = name
        speaker.role = role
        speaker.label = make_label(name, role)
        if speaker.is_chair:
            speaker.chair_name = self.state.get("chair")
        self.b.start_speech(speaker)
        first = True
        for kind, s in remainder:
            if kind == "t":
                if first:
                    s = re.sub(r"^[\s.,:;]+", "", s)
                first = False
                if not ONLY_DOTS.match(s):
                    self.b.add_text(s)
            else:
                first = False
                self._emit_italic(s)

    def _emit_italic(self, text: str):
        parts = split_italic(text)
        if any(kind == "note" for kind, _ in parts):
            for kind, part in parts:
                self.b.add_note(part) if kind == "note" else self.b.add_text(part)
        elif text.strip() and (
            (self.b.ends_with_open_paren() and ")" not in text)
            or (text.lstrip().startswith("(") and text.count("(") > text.count(")"))
        ):
            self._flush_paren_italic()
            self.paren_italic = text
        else:
            self.b.add_text(text)

    def _flush_paren_italic(self, next_text: str | None = None) -> str | None:
        """Resolves a pending '(<I>...</I>' run. Returns what is left of next_text."""
        if self.paren_italic is None:
            return next_text
        italic, self.paren_italic = self.paren_italic, None
        if next_text is not None and next_text.lstrip().startswith(")"):
            if clean_text(italic).startswith("("):  # <I>(Proteste ...</I>)
                self.b.add_note(clean_text(italic) + ")")
            else:  # (<I>Applausi</I>)
                self.b.pop_open_paren()
                self.b.add_note("(" + clean_text(italic) + ")")
            return next_text.lstrip()[1:]
        if clean_text(italic).startswith("("):
            self.b.add_note(italic)  # the source forgot the closing parenthesis
        else:
            self.b.add_text(italic)
        return next_text

    def _emit_bold(self, text: str):
        cleaned = clean_text(text)
        m = PROCEDURAL.match(cleaned)
        if m and m.group(1).lower() == "comincia":
            self.b.heading(cleaned)
        elif m:
            self.b.neutral_text(cleaned)
        else:
            self.b.add_text(text)

    def _finish_hcap(self):
        text = clean_text("".join(self.hcap))
        self.hcap = None
        page = PAGE.match(text)
        if page:
            if self.heading is not None:
                self._finish_heading(keep_open=True)  # the part before the page break
            self.b.set_page(int(page.group(1)))
        elif self.heading is not None:
            self.heading["buf"].append(" " + text + " ")
        elif BOILERPLATE.match(text):
            if self.is_first_file and not self.tables_only:
                self.b.heading(text)
        elif text and not self.tables_only:
            self.b.heading(text)

    def _finish_heading(self, keep_open: bool = False):
        heading = self.heading
        if keep_open:
            self.heading = {**heading, "buf": []}
        else:
            self.heading = None
        text = clean_text("".join(heading["buf"]))
        if PAGE.match(text):
            self.b.set_page(int(PAGE.match(text).group(1)))
            return
        if not text or ONLY_DOTS.match(text) or self.tables_only:
            return
        if heading["kind"] == "susp":
            self.b.neutral_text(text)
            return
        if heading["kind"] == "center":
            m = PRESIDENZA.search(text)
            if m:
                self.state["chair"] = clean_text(m.group("name"))
                self.state["chairs_seen"].append(self.state["chair"])
            elif BOILERPLATE.match(text) and not self.is_first_file:
                return
        if PROCEDURAL.match(text) and not PROCEDURAL.match(text).group(1).lower() == "comincia":
            self.b.neutral_text(text)
            return
        self.b.heading(text)

    # ---------------------------------------------------------------- tables
    def _table_tag(self, tag, attrs):
        t = self.table
        if tag == "tr":
            t["row"] = []
            t["rows"].append(t["row"])
        elif tag in ("td", "th"):
            if t["row"] is None:
                t["row"] = []
                t["rows"].append(t["row"])
            t["cell"] = []
            t["row"].append(t["cell"])
        elif tag == "img" and attrs.get("alt", "").strip().lower() in NAV_ALTS:
            t["nav"] = True
        elif tag == "a" and NAV_HREF.search(attrs.get("href", "")):
            t["nav"] = True

    def _table_end(self, tag):
        if tag in ("td", "th"):
            self.table["cell"] = None
        elif tag == "tr":
            self.table["row"] = None
            self.table["cell"] = None

    def _finish_table(self):
        t, self.table = self.table, None
        if t["nav"]:
            return
        rows = [["".join(cell) for cell in row] for row in t["rows"]]
        markdown = rows_to_markdown(rows)
        if markdown:
            self.b.add_table(markdown)


def parse_family_b(
    files: dict[str, bytes],
    sections: list[str],
    base_url: str,
    is_known_speaker: Callable[[str], bool] = lambda name: False,
) -> tuple[list[dict], dict]:
    """
    files: raw bytes by file name (s000.htm, spres.htm, v000.htm, s010.htm, ...).
    Returns (items, info) where info has the chair chain and parsing stats.
    """

    def decode(name):
        return files[name].decode("cp1252", errors="replace") if name in files else ""

    index_html = decode("s000.htm")
    spres_chairs = parse_spres_chairs(decode("spres.htm"))
    state = {
        "chair": spres_chairs[0] if spres_chairs else None,
        "chairs_seen": [],
        "groups": parse_index_groups(index_html),
        "stats": {"unknown_anchors": {}},
    }
    builder = ItemBuilder(base_url + (sections[0] if sections else "s000.htm"))
    seen_digests = {}
    duplicates = []
    for i, name in enumerate(sections):
        if name not in files:
            continue
        digest = hashlib.sha256(files[name]).hexdigest()
        if digest in seen_digests:
            # Publishing error on the server: s13_045's s110.htm is a copy of s100.htm
            # (the index lists different content for it). Skip it, record the gap.
            duplicates.append(f"{name}=={seen_digests[digest]}")
            continue
        seen_digests[digest] = name
        builder.set_source(base_url + name)
        parser = LegacySectionParser(builder, state, name, i == 0, is_known_speaker)
        parser.feed(decode(name))
        parser.close()
        builder.close()

    if "v000.htm" in files:
        votes_html = decode("v000.htm")
        if re.search(r"<TABLE", votes_html, flags=re.I):
            builder.set_source(base_url + "v000.htm")
            builder.heading("VOTAZIONI QUALIFICATE EFFETTUATE MEDIANTE PROCEDIMENTO ELETTRONICO")
            parser = LegacySectionParser(builder, state, "v000.htm", False, is_known_speaker, tables_only=True)
            parser.feed(votes_html)
            parser.close()

    items = builder.finish()
    info = {
        "spres_chairs": spres_chairs,
        "chairs_seen": state["chairs_seen"],
        "groups": len(state["groups"]),
        "duplicate_sections": duplicates,
        **state["stats"],
    }
    return items, info
