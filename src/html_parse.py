"""
Parse stage of the HTML pipeline: shared item builder and the parser for the
single-file XHTML reports of legislatures XV-XIX ("family A").

Both parsers produce the item schema of the PDF pipeline:
    speaker, type, content, page_number_in_pdf, speaker_uri
plus three optional keys: speaker_group, intervention_id, source_url.
`speaker_uri` is filled by src/html_link.py; parsers leave a private `_speaker`
(SpeakerInfo) on each item for that purpose, which is removed before saving.

Mapping principles (kept identical for both families):
  * headings, the presidency line and "La seduta comincia" -> section-header
  * one `text` item per paragraph, split at inline notes and page breaks, so an
    item never spans two printed pages
  * parenthesised italic runs "(Applausi ...)" -> `note` with speaker "none"
  * tables -> one `table` item in pipe-markdown
  * page_number_in_pdf = printed page ("Pag. N") renumbered to start at 1
"""

import re
import warnings
from dataclasses import dataclass

from bs4 import BeautifulSoup, Comment, NavigableString, Tag, XMLParsedAsHTMLWarning

# The reports are XHTML served as text/html; the lxml HTML parser handles them fine.
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

PERSON_URI_PREFIX = "http://dati.camera.it/ocd/persona.rdf/p"

_WS = re.compile(r"\s+")
_PAGE = re.compile(r"Pag\.?\s*(\d+)", re.I)
_PROCEDURAL_START = re.compile(r"^\(?\s*La seduta comincia", re.I)
_LEADING_PUNCT = re.compile(r"^\s*([.,;:!?]+)\s*")


def clean_text(text: str) -> str:
    text = (text or "").replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    return _WS.sub(" ", text).strip()


def is_note_text(text: str) -> bool:
    """
    One parenthesised remark such as '(Applausi).', '(vedi allegato A):' or
    '[(Applausi dei deputati del gruppo UDC (Unione dei ...))]'.
    """
    t = clean_text(text).rstrip(".,;:!? ")
    if t.startswith("[") and t.endswith("]"):
        t = t[1:-1].strip()
    if len(t) <= 2 or not t.startswith("(") or not t.endswith(")"):
        return False
    depth = 0
    for i, ch in enumerate(t):
        depth += (ch == "(") - (ch == ")")
        if depth < 0 or (depth == 0 and i < len(t) - 1):
            return False  # closes before the end: not a single remark
    return depth == 0


# Stage directions written as plain text, e.g. "... altrui (Applausi dei deputati ...)."
# Source typos are tolerated: "Applausii", "Commentidei deputati", and a closing
# parenthesis dropped at the end of the paragraph or before "]".
STAGE_DIRECTION = re.compile(
    r"\[?\((?:(?:vivi|vivissimi|prolungati|generali|nutriti|vive|forti)\s+)?"
    r"(?:applausi|commenti|proteste|rumori|interruzion[ei]|ilarità|approvazioni|si ride|una voce|voci|segni di)"
    r"\w*(?:[^()\]]|\([^()]*\))*(?:\)\]?|\]|$)[.,;:!?]?",
    re.I,
)
_TRAILING_NOTE = re.compile(
    r"^(?P<pre>.*?\S)\s*(?P<note>\[?\((?:[^()]|\([^()]*\)){8,}\)\]?)(?P<post>[.,;:]?)\s*$", re.S
)


def split_italic(text: str) -> list[tuple[str, str]]:
    """
    Splits an italic run into text and notes. Usually the whole run is a note,
    but a foreign word can share it: 'internet (Applausi dei deputati ...)'.
    """
    if is_note_text(text):
        return [("note", text)]
    m = _TRAILING_NOTE.match(clean_text(text))
    if m:
        return [("text", m.group("pre") + " "), ("note", m.group("note") + m.group("post"))]
    return [("text", text)]


def rows_to_markdown(rows: list[list[str]]) -> str:
    rows = [[clean_text(c) for c in row] for row in rows]
    rows = [row for row in rows if any(row)]
    return "\n".join("| " + " | ".join(row) + " |" for row in rows)


@dataclass
class SpeakerInfo:
    label: str  # speaker string written to the output, e.g. "MATTEO PIANTEDOSI, MINISTRO DELL'INTERNO"
    name: str = ""  # displayed name only, e.g. "MATTEO PIANTEDOSI" or "PRESIDENTE"
    role: str | None = None
    group: str | None = None
    person_id: str | None = None  # family A: idPersona from the speaker link
    anchor: str | None = None  # family B: anchor name, e.g. "Cherchi Salvatore"
    is_chair: bool = False
    chair_name: str | None = None  # family B: name of the chair when PRESIDENTE speaks
    intervention_id: str | None = None


def make_label(name: str, role: str | None) -> str:
    name = clean_text(name).upper()
    role = clean_text(role or "").strip(" ,.;:").upper()
    return f"{name}, {role}" if role else name


class ItemBuilder:
    """Accumulates text into items, tracking the printed page and the current speaker."""

    def __init__(self, source_url: str):
        self.items: list[dict] = []
        self.source_url = source_url
        self.first_page: int | None = None
        self.page = 1
        self.speaker: SpeakerInfo | None = None
        self._buf: list[str] = []
        self._after_note = False
        self._strip_lead = False

    # -- state ---------------------------------------------------------------
    def set_source(self, url: str) -> None:
        self.close()
        self.source_url = url

    def set_page(self, printed: int) -> None:
        self.close()
        if self.first_page is None:
            self.first_page = printed
        self.page = max(1, printed - self.first_page + 1)

    def start_speech(self, speaker: SpeakerInfo, strip_leading_punct: bool = False) -> None:
        self.close()
        self.speaker = speaker
        self._after_note = False
        self._strip_lead = strip_leading_punct

    def end_speech(self) -> None:
        """Following text is neutral (speaker 'none')."""
        self.close()
        self.speaker = None

    # -- content ---------------------------------------------------------------
    def heading(self, text: str) -> None:
        self.end_speech()
        text = clean_text(text)
        if text:
            self._emit("section-header", text, None, None)

    def neutral_text(self, text: str) -> None:
        self.end_speech()
        text = clean_text(text)
        if text:
            self._emit("text", text, None, None)

    def add_text(self, text: str) -> None:
        if not text:
            return
        if self._strip_lead and text.strip():
            self._strip_lead = False
            text = re.sub(r"^[\s.,:;]+", "", text)
        if self._after_note and text.strip():
            self._after_note = False
            m = _LEADING_PUNCT.match(text)
            if m and not self._buf:
                self._attach_punctuation(m.group(1))
                text = text[m.end():]
        self._buf.append(text)

    def paragraph_break(self) -> None:
        self.close()

    def ends_with_open_paren(self) -> bool:
        return "".join(self._buf).rstrip().endswith("(")

    def pop_open_paren(self) -> None:
        joined = "".join(self._buf).rstrip()
        if joined.endswith("("):
            self._buf = [joined[:-1]]

    def add_note(self, text: str) -> None:
        self.close()
        text = clean_text(text)
        if text:
            intervention = self.speaker.intervention_id if self.speaker else None
            self._emit("note", text, None, intervention)
            self._after_note = True

    def footnote(self, text: str) -> None:
        self.close()
        text = clean_text(text)
        if text:
            self._emit("footnote", text, None, None)

    def add_table(self, markdown: str) -> None:
        self.end_speech()
        if markdown.strip():
            self._emit("table", markdown, None, None)

    def close(self) -> None:
        text = clean_text("".join(self._buf))
        self._buf = []
        if not text:
            return
        if not re.search(r"\w", text):
            # A stray punctuation run (e.g. the "." closing a note): keep it on the previous item.
            self._attach_punctuation(text)
            return
        speaker = self.speaker
        intervention = speaker.intervention_id if speaker else None
        pos = 0
        for m in STAGE_DIRECTION.finditer(text):
            before = text[pos:m.start()].strip()
            if re.search(r"\w", before):
                self._emit("text", before, speaker, intervention)
            self._emit("note", m.group(0), None, intervention)
            pos = m.end()
        rest = text[pos:].strip()
        if re.search(r"\w", rest):
            self._emit("text", rest, speaker, intervention)
        elif rest:
            self._attach_punctuation(rest)

    def finish(self) -> list[dict]:
        self.close()
        return self.items

    # -- internals ---------------------------------------------------------------
    def _attach_punctuation(self, punct: str) -> None:
        if not self.items:
            return
        last = self.items[-1]
        if punct.startswith(".") or last["type"] != "note":
            last["content"] = last["content"] + punct
            return
        # ",;:" after a note belongs to the sentence the note interrupted.
        if len(self.items) >= 2 and self.items[-2]["type"] == "text":
            self.items[-2]["content"] = self.items[-2]["content"] + punct
        else:
            last["content"] = last["content"] + punct

    def _emit(self, item_type: str, content: str, speaker: SpeakerInfo | None, intervention_id: str | None) -> None:
        self.items.append(
            {
                "speaker": speaker.label if speaker else "none",
                "type": item_type,
                "content": content,
                "page_number_in_pdf": self.page,
                "speaker_uri": ["none"],
                "speaker_group": speaker.group if speaker else None,
                "intervention_id": intervention_id,
                "source_url": self.source_url,
                "_speaker": speaker,
            }
        )


# --------------------------------------------------------------------------- #
# Family A: legislatures XV-XIX
# --------------------------------------------------------------------------- #

HEADING_CLASSES = {"center", "centerBold", "presidenza", "titolo", "sottotitolo"}
NEUTRAL_AFTER = re.compile(r"\.(odg)\.")
CONTINUATION_ID = re.compile(r"(?:^iv\.\d+|\.int\d+)\.progressivo\d+$")
NEUTRAL_ID = re.compile(r"\.progressivo\d+$")
ID_PERSONA = re.compile(r"idPersona=(\d+)")
# Speaker links, including the rare placeholder "idPersona=xxx" (s19_397).
SPEAKER_LINK = re.compile(r"idPersona=|schedaDeputato|getSchedaPersonale", re.I)
# 'PRESIDENTE. text' / 'NAME, Role. text' at the start of a line inside a paragraph
SPEAKER_TEXT = re.compile(r"^\s*([A-ZÀ-ÖØ-Ý][A-ZÀ-ÖØ-Ý'’ .-]{2,60}?)\s*(?:,\s*([^.]{2,120}?))?\s*\.\s+")


def _is_chair_typo(name: str) -> bool:
    """PRESIDENTE and its misspellings in the source (PRESIDENE, PRESDENTE, PRESIDENZA)."""
    name = clean_text(name).upper()
    if name in ("PRESIDENTE", "PRESIDENZA"):
        return True
    if not name.startswith("PRES") or abs(len(name) - 10) > 2:
        return False
    # edit distance <= 2 from PRESIDENTE
    a, b = name, "PRESIDENTE"
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= 2


def _looks_like_speech_header(a: Tag) -> bool:
    """A speaker link is followed by '. text', ', <em>Role</em>' or ' (<span>GROUP</span>)'."""
    nxt = a.next_sibling
    while isinstance(nxt, NavigableString) and not nxt.strip():
        nxt = nxt.next_sibling
    if isinstance(nxt, Tag):
        return nxt.name in ("em", "i", "span")
    if isinstance(nxt, NavigableString):
        s = str(nxt).lstrip()
        if s.startswith((".", ":", "(")):
            return True
        if s.startswith(","):
            following = nxt.next_sibling
            return s[1:].strip() == "" and isinstance(following, Tag) and following.name in ("em", "i")
    return nxt is None


def _classes(tag: Tag) -> list[str]:
    return tag.get("class") or []


def _is_page_marker(tag: Tag) -> bool:
    return tag.name == "span" and "numeroPagina" in _classes(tag)


def _page_number(tag: Tag) -> int | None:
    # Errata blocks repeat the original page numbers ("pag0073.corrige0001")
    # inside the corrected text; the running page is kept there.
    if "corrige" in (tag.get("id") or ""):
        return None
    m = _PAGE.search(tag.get_text(" "))
    return int(m.group(1)) if m else None


class FamilyAParser:
    def __init__(self, html: bytes, source_url: str):
        text = html.decode("utf-8-sig", errors="replace") if isinstance(html, bytes) else html
        self.soup = BeautifulSoup(text, "lxml")
        self.builder = ItemBuilder(source_url)
        self.stats = {"unknown_classes": {}, "unlinked_interventions": 0, "interventions": 0}
        # display name / title name -> idPersona, to resolve the rare intervento without link
        self.name_to_id: dict[str, str] = {}
        self._last_chair_id: str | None = None
        self._eat_close_paren = False  # the ")" of "(<em>Commenti</em>)" already went into a note
        self._open_note: list[str] | None = None  # note spread over several inline nodes
        self._pending_pages: list[int] = []  # page markers found inside a note

    # -- entry point -----------------------------------------------------------
    def parse(self) -> list[dict]:
        root = self.soup.find("div", id="wrapper") or self.soup.body or self.soup
        self._collect_person_links(root)
        self._walk_blocks(root)
        self._flush_open_note()
        return self.builder.finish()

    def _collect_person_links(self, root: Tag) -> None:
        for a in root.find_all("a", href=ID_PERSONA):
            pid = ID_PERSONA.search(a["href"]).group(1)
            text = clean_text(a.get_text())
            if text and text != "PRESIDENTE":
                self.name_to_id.setdefault(text.upper(), pid)
            title = a.get("title", "")
            if ":" in title:
                # "Vai alla scheda personale: CASU Andrea" -> "ANDREA CASU"
                parts = title.split(":", 1)[1].strip().split()
                surname = [p for p in parts if p.isupper()]
                given = [p for p in parts if not p.isupper()]
                if surname and given:
                    self.name_to_id.setdefault(" ".join(given + surname).upper(), pid)

    # -- block level -----------------------------------------------------------
    def _walk_blocks(self, node: Tag) -> None:
        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                if child.strip():
                    self.builder.add_text(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            if child.name == "div" and child.get("id") == "navigator":
                continue
            if child.name in ("script", "style", "hr", "head"):
                continue
            if _is_page_marker(child):
                n = _page_number(child)
                if n is not None:
                    self.builder.set_page(n)
                continue
            if child.name == "table":
                self.builder.add_table(self._table_markdown(child))
                continue
            if child.name == "p":
                self._paragraph(child)
                continue
            self._walk_blocks(child)  # div and other containers

    def _paragraph(self, p: Tag) -> None:
        self._flush_open_note()
        classes = _classes(p)
        cls = classes[0] if classes else ""
        pid = p.get("id", "")
        b = self.builder

        if cls in HEADING_CLASSES or cls.startswith(("titolo", "sottotitolo")):
            b.heading(self._plain_text(p))
            return
        if cls == "avviso":
            text = self._plain_text(p)
            if _PROCEDURAL_START.match(text):
                b.heading(text)
            else:
                b.neutral_text(text)
            return
        if cls in ("errata_corrige",):
            b.end_speech()
            b.add_note(self._plain_text(p))
            return
        if cls == "note":  # "(*) I tempi indicati sono stati in parte utilizzati ..."
            b.end_speech()
            b.footnote(self._plain_text(p))
            return
        if cls == "intervento":
            self._intervento(p)
            return
        if cls == "interventoVirtuale":
            if NEUTRAL_AFTER.search(pid):
                b.end_speech()
            else:
                b.paragraph_break()
            self._inline(p, at_start=True)
            b.paragraph_break()
            return
        if not cls:
            if CONTINUATION_ID.search(pid):
                b.paragraph_break()
            elif NEUTRAL_ID.search(pid) or not pid:
                b.end_speech()
            else:
                self._count_unknown(f"p#{re.sub(r'[0-9]+', 'N', pid)}")
                b.end_speech()
            self._inline(p, at_start=True)
            b.paragraph_break()
            return
        self._count_unknown(cls)
        b.end_speech()
        self._inline(p, at_start=True)
        b.paragraph_break()

    def _count_unknown(self, key: str) -> None:
        self.stats["unknown_classes"][key] = self.stats["unknown_classes"].get(key, 0) + 1

    # -- speeches ---------------------------------------------------------------
    def _intervento(self, p: Tag) -> None:
        self.stats["interventions"] += 1
        speaker = self._split_speech_header(p)
        if speaker is None:
            speaker = self._header_from_text(p)
        if speaker is None:
            # No speaker link at the start (e.g. an errata-corrige block whose
            # replacement text carries the link): walk it as a new line, which
            # starts a speech if a speaker appears; otherwise the text stays with
            # the current speaker.
            before = self.builder.speaker
            self.builder.paragraph_break()
            self._inline(p, at_start=True)
            self.builder.paragraph_break()
            if self.builder.speaker is before:
                self.stats["unlinked_interventions"] += 1
            return
        speaker.intervention_id = p.get("id") or None
        self.builder.start_speech(speaker)
        self._inline(p, at_start=False)
        self.builder.paragraph_break()

    def _split_speech_header(self, p: Tag) -> SpeakerInfo | None:
        """Consumes '<a idPersona>NAME</a> (<span>GROUP</span>), <em>Role</em>.' from p."""
        first = next((c for c in p.children if not (isinstance(c, NavigableString) and not c.strip())), None)
        if not (isinstance(first, Tag) and first.name == "a" and SPEAKER_LINK.search(first.get("href", ""))):
            return None
        name = clean_text(first.get_text())
        id_match = ID_PERSONA.search(first["href"])
        if id_match:
            person_id = id_match.group(1)
        else:
            # Placeholder link "idPersona=xxx" (editing slips in XVII-XIX).
            self.stats["placeholder_links"] = self.stats.get("placeholder_links", 0) + 1
            if not _looks_like_speech_header(first):
                # e.g. '<a ...>L'IDLO</a>, ad esempio, promuove...': plain text wrongly
                # linked; the paragraph continues the current speech.
                return None
            if _is_chair_typo(name):
                name = "PRESIDENTE"
                person_id = self._last_chair_id
            else:
                person_id = self.name_to_id.get(name.upper())  # else resolved by the roster
        first.extract()
        group, role = None, None
        while True:
            c = next((c for c in p.children if not (isinstance(c, NavigableString) and not c.strip())), None)
            if c is None:
                break
            if isinstance(c, NavigableString):
                s = str(c)
                m = re.match(r"^\s*([(),.:;]*)\s*", s)
                rest = s[m.end():]
                if not rest:  # pure punctuation such as " (" or "), "
                    c.extract()
                    continue
                c.replace_with(rest)
                break
            if c.name == "span" and not _is_page_marker(c) and group is None:
                group = clean_text(c.get_text()) or None
                c.extract()
                continue
            # The chair never has a role: "PRESIDENTE, <em>rebus sic stantibus</em>, ..." is speech.
            if c.name in ("em", "i") and role is None and not is_note_text(c.get_text()) \
                    and name.upper() != "PRESIDENTE":
                role = clean_text(c.get_text()).strip(" ,.;:") or None
                c.extract()
                continue
            break
        is_chair = name.upper() == "PRESIDENTE"
        if is_chair and person_id:
            self._last_chair_id = person_id
        return SpeakerInfo(
            label=make_label(name, role),
            name=name.upper(),
            role=role,
            group=group,
            person_id=person_id,
            is_chair=is_chair,
        )

    def _header_from_text(self, p: Tag) -> SpeakerInfo | None:
        """Fallback for an intervento without speaker link: 'NAME[, Role]. text'."""
        first = next((c for c in p.children if not (isinstance(c, NavigableString) and not c.strip())), None)
        if not isinstance(first, NavigableString):
            return None
        m = re.match(r"^\s*([A-ZÀ-ÖØ-Ý][A-ZÀ-ÖØ-Ý'’ .-]{2,60}?)\s*(?:,\s*([^.]{2,120}?))?\s*\.\s*", str(first))
        if not m:
            return None
        name = clean_text(m.group(1))
        if name == "PRESIDENTE":
            person_id = self._last_chair_id
        else:
            person_id = self.name_to_id.get(name.upper())
        if person_id is None and name != "PRESIDENTE":
            return None
        first.replace_with(str(first)[m.end():])
        role = m.group(2)
        return SpeakerInfo(
            label=make_label(name, role),
            name=name.upper(),
            role=role,
            person_id=person_id,
            is_chair=name == "PRESIDENTE",
        )

    # -- inline content ---------------------------------------------------------
    def _inline(self, node: Tag, at_start: bool = False) -> bool:
        """
        Walks inline content. `at_start` marks the beginning of a line (start of a
        paragraph or after <br/>), where a new speaker may begin without a new
        <p class="intervento">, e.g. '<br />PRESIDENTE. Sono così esaurite...'.
        Returns whether the walk ended at the start of a line.
        """
        b = self.builder
        for child in list(node.children):
            if isinstance(child, Comment):
                continue
            if self._open_note is not None:
                piece = self._text_of(child)
                continues = (
                    (isinstance(child, Tag) and child.name in ("em", "i", "a", "span", "sup", "sub"))
                    or len(piece.strip()) <= 3
                    or piece.lstrip().startswith(")")
                )
                if not continues:
                    # The source never closes the parenthesis: end the note here.
                    self._flush_open_note()
                else:
                    self._open_note.append(piece)
            if self._open_note is not None:
                joined = "".join(self._open_note)
                if joined.count("(") <= joined.count(")"):
                    note, self._open_note = joined, None
                    close = note.rfind(")") + 1
                    b.add_note(note[:close])
                    self._apply_pending_pages()
                    rest = note[close:]
                    if rest.strip():
                        b.add_text(rest)
                continue
            if isinstance(child, NavigableString):
                text = str(child)
                if self._eat_close_paren and text.strip():
                    self._eat_close_paren = False
                    text = text.lstrip()[1:] if text.lstrip().startswith(")") else text
                if at_start and text.strip():
                    text = self._line_start_speaker(text, node)
                    at_start = False
                b.add_text(text)
                continue
            if not isinstance(child, Tag):
                continue
            classes = _classes(child)
            if child.name == "br":
                b.paragraph_break()
                at_start = True
            elif _is_page_marker(child):
                n = _page_number(child)
                if n is not None:
                    b.set_page(n)
            elif at_start and child.name == "a" and ID_PERSONA.search(child.get("href", "")):
                self._line_start_link(child, node)
                at_start = False
            elif child.name == "span" and "errataCorrige" in classes:
                self._errata(child)
                at_start = False
            elif child.name == "span" and "paragrafo" in classes:
                b.paragraph_break()
                at_start = self._inline(child, at_start=True)
            elif child.name in ("em", "i") and self._italic(child):
                at_start = False
            elif child.name == "table":
                b.add_table(self._table_markdown(child))
                at_start = True
            elif child.name in ("script", "style"):
                continue
            else:
                at_start = self._inline(child, at_start)
        return at_start

    def _text_of(self, node) -> str:
        """Inline text with <br/> as a space; page markers are applied, not returned."""
        if isinstance(node, NavigableString):
            return str(node)
        pieces = []
        for el in node.descendants if node.name != "br" else []:
            if isinstance(el, Tag) and _is_page_marker(el):
                n = _page_number(el)
                if n is not None:
                    self._pending_pages.append(n)
            elif isinstance(el, Tag) and el.name == "br":
                pieces.append(" ")
            elif isinstance(el, NavigableString) and not isinstance(el, Comment):
                if not any(isinstance(a, Tag) and _is_page_marker(a) for a in el.parents):
                    pieces.append(str(el))
        return " " if node.name == "br" else "".join(pieces)

    def _apply_pending_pages(self) -> None:
        for n in self._pending_pages:
            self.builder.set_page(n)
        self._pending_pages = []

    def _flush_open_note(self) -> None:
        if self._open_note is not None:
            note, self._open_note = clean_text("".join(self._open_note)), None
            self.builder.add_note(note)
        self._apply_pending_pages()

    def _italic(self, em: Tag) -> bool:
        """Emits an italic run that holds a note; returns False for plain italics."""
        pages_before = len(self._pending_pages)
        text = self._text_of(em)
        parts = split_italic(text)
        if any(kind == "note" for kind, _ in parts):
            for kind, part in parts:
                self.builder.add_note(part) if kind == "note" else self.builder.add_text(part)
            self._apply_pending_pages()
            return True
        if self._paren_outside(em, text):
            self._apply_pending_pages()
            return True
        if clean_text(text).startswith("(") and text.count("(") > text.count(")"):
            self._open_note = [text]
            return True
        del self._pending_pages[pages_before:]  # plain italics: walked again by _inline
        return False

    def _paren_outside(self, em: Tag, raw_text: str) -> bool:
        """'(<em>Commenti</em>)' or '<em>(Proteste ...</em>)': emits the note, returns True."""
        text = clean_text(raw_text)
        nxt = em.next_sibling
        closes = isinstance(nxt, NavigableString) and str(nxt).lstrip().startswith(")")
        if not text or not closes or ")" in text:
            return False
        if text.startswith("("):
            note = text + ")"
        elif self.builder.ends_with_open_paren():
            self.builder.pop_open_paren()
            note = "(" + text + ")"
        else:
            return False
        self.builder.add_note(note)
        self._eat_close_paren = True
        return True

    def _intervention_id(self, node: Tag) -> str | None:
        p = node if node.name == "p" else node.find_parent("p")
        return p.get("id") if p is not None else None

    def _line_start_link(self, a: Tag, node: Tag) -> None:
        person_id = ID_PERSONA.search(a["href"]).group(1)
        name = clean_text(a.get_text()).upper()
        if name == "PRESIDENTE":
            self._last_chair_id = person_id
        self.stats["inline_speaker_changes"] = self.stats.get("inline_speaker_changes", 0) + 1
        speaker = SpeakerInfo(
            label=name,
            name=name,
            person_id=person_id,
            is_chair=name == "PRESIDENTE",
            intervention_id=self._intervention_id(node),
        )
        self.builder.start_speech(speaker, strip_leading_punct=True)

    def _line_start_speaker(self, text: str, node: Tag) -> str:
        m = SPEAKER_TEXT.match(text)
        if not m:
            return text
        name = clean_text(m.group(1)).upper()
        person_id = self._last_chair_id if name == "PRESIDENTE" else self.name_to_id.get(name)
        if person_id is None:
            return text
        self.stats["inline_speaker_changes"] = self.stats.get("inline_speaker_changes", 0) + 1
        role = m.group(2)
        speaker = SpeakerInfo(
            label=make_label(name, role),
            name=name,
            role=role,
            person_id=person_id,
            is_chair=name == "PRESIDENTE",
            intervention_id=self._intervention_id(node),
        )
        self.builder.start_speech(speaker)
        return text[m.end():]

    def _errata(self, span: Tag) -> None:
        """'Testo sostituito con errata corrige volante' + the replacement text."""
        b = self.builder
        editorial = []
        for child in span.children:
            if isinstance(child, Tag) and "testoErrataCorrige" in _classes(child):
                if clean_text("".join(editorial)):
                    b.add_note(clean_text("".join(editorial)))
                    editorial = []
                b.paragraph_break()
                self._inline(child, at_start=True)
            elif isinstance(child, (Tag, NavigableString)) and not isinstance(child, Comment):
                editorial.append(child.get_text() if isinstance(child, Tag) else str(child))
        if clean_text("".join(editorial)):
            b.add_note(clean_text("".join(editorial)))

    def _plain_text(self, node: Tag) -> str:
        """Text of a heading-like block; page markers inside it still move the page."""
        pieces = []
        for el in node.descendants:
            if isinstance(el, Tag) and _is_page_marker(el):
                n = _page_number(el)
                if n is not None:
                    self.builder.set_page(n)
            elif isinstance(el, NavigableString) and not isinstance(el, Comment):
                if not any(_is_page_marker(parent) for parent in el.parents if isinstance(parent, Tag)):
                    pieces.append(str(el))
            elif isinstance(el, Tag) and el.name == "br":
                pieces.append(" ")
        return clean_text("".join(pieces))

    @staticmethod
    def _table_markdown(table: Tag) -> str:
        rows = []
        for tr in table.find_all("tr"):
            cells = [cell.get_text(" ") for cell in tr.find_all(["td", "th"])]
            rows.append(cells)
        return rows_to_markdown(rows)


def parse_family_a(html: bytes, source_url: str) -> tuple[list[dict], dict]:
    parser = FamilyAParser(html, source_url)
    items = parser.parse()
    return items, parser.stats
