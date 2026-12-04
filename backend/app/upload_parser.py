"""Extract inert evidence from already-quarantined upload bytes."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from html.parser import HTMLParser
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import unicodedata


PARSER_REVISION = "upload-parser-v2"
CHUNKER_REVISION = "section-characters-v1"
MAX_BYTES = 10 * 1024 * 1024
MAX_CHARACTERS = 2_000_000
MAX_CHUNKS = 20_000
MAX_SECONDS = 60
CHUNK_CHARACTERS = 1_000
HTML_FEED_CHARACTERS = 8_192
MAX_HTML_BUFFER = 65_536
MAX_SUPPRESSED_DEPTH = 64

FORMATS = {"html": "html", "htm": "html", "md": "markdown", "markdown": "markdown", "txt": "text"}
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}
BINARY_PREFIXES = (b"%PDF-", b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\x1f\x8b",
                   b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07", b"\x7fELF",
                   b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a",
                   b"!<arch>\n", b"!<thin>\n")
NON_TEXT_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
MAX_ANCHOR_CHARACTERS = 128
HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
BLOCKS = frozenset({"address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
                    "figcaption", "figure", "footer", "header", "hr", "li", "main", "nav", "ol",
                    "p", "pre", "section", "table", "tbody", "td", "th", "tr", "ul"})
SUPPRESSED_RAW_TEXT = ("iframe", "noembed", "noframes", "script", "style", "textarea", "title")
FOREIGN_ELEMENTS = frozenset({"math", "svg"})
HEAD_ELEMENTS = frozenset({"base", "link", "meta", "noscript", "script", "style", "template", "title"})
SUPPRESSED = FOREIGN_ELEMENTS.union(SUPPRESSED_RAW_TEXT, {
    "audio", "canvas", "head", "noscript", "object", "template", "video",
})
ATX_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
SETEXT = re.compile(r" {0,3}(?:=+|-+)[ \t]*")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
MARKDOWN_LINE = re.compile(r"[^\n]*\n|[^\n]+\Z")


class UploadRejected(Exception):
    """A stable rejection code safe to record without the upload contents."""


@dataclass(frozen=True)
class ParseLimits:
    max_bytes: int = MAX_BYTES
    max_characters: int = MAX_CHARACTERS
    max_chunks: int = MAX_CHUNKS
    seconds: float = MAX_SECONDS

    def __post_init__(self):
        for value, maximum in ((self.max_bytes, MAX_BYTES), (self.max_characters, MAX_CHARACTERS),
                               (self.max_chunks, MAX_CHUNKS)):
            if type(value) is not int or not 0 < value <= maximum:
                raise ValueError("invalid parser limit")
        if (type(self.seconds) not in {int, float} or not math.isfinite(self.seconds)
                or not 0 < self.seconds <= MAX_SECONDS):
            raise ValueError("invalid parser deadline")


@dataclass(frozen=True)
class Section:
    anchor: str
    heading: str
    content: str


@dataclass(frozen=True)
class Chunk:
    section_ordinal: int
    content: str


@dataclass(frozen=True)
class ParsedUpload:
    format: str
    source_sha256: str
    source_notice: str
    sections: tuple[Section, ...]
    chunks: tuple[Chunk, ...]
    parser_revision: str = PARSER_REVISION
    chunker_revision: str = CHUNKER_REVISION
    truncated: bool = False


def upload_format(filename: str) -> str:
    """Validate a display basename without resolving, opening or normalizing a path."""
    if not isinstance(filename, str) or not 1 <= len(filename) <= 255 or not filename.isprintable():
        raise UploadRejected("unsafe_filename")
    name = unicodedata.normalize("NFKC", filename)
    if (name in {".", ".."} or name != name.strip() or name.endswith(".")
            or any(char in name for char in '<>:"/\\|?*%')
            or name.partition(".")[0].rstrip().upper() in WINDOWS_DEVICES):
        raise UploadRejected("unsafe_filename")
    stem, _, extension = name.rpartition(".")
    if stem and extension.lower() in FORMATS:
        return FORMATS[extension.lower()]
    raise UploadRejected("unsupported_type")


def parse_upload(filename: str, payload: bytes, *, source_notice: str, rights_confirmed: bool,
                 limits: ParseLimits = ParseLimits(), before_chunking=None) -> ParsedUpload:
    """Return immutable plain text and provenance, or reject without returning partial output."""
    kind = upload_format(filename)
    if (rights_confirmed is not True or not isinstance(source_notice, str)
            or not 1 <= len(source_notice) <= 4_000 or not source_notice.strip()
            or NON_TEXT_CHARACTERS.search(source_notice)):
        raise UploadRejected("rights_required")
    if not 0 < len(payload) <= limits.max_bytes:
        raise UploadRejected("upload_size")

    command = [sys.executable, "-I", "-S", str(Path(__file__).resolve()), kind,
               str(limits.max_bytes), str(limits.max_characters), str(limits.max_chunks)]
    output = run_worker(command, payload, limits.seconds)
    try:
        response = json.loads(output)
    except (UnicodeError, ValueError):
        raise UploadRejected("parser_failed") from None
    if "rejected" in response:
        raise UploadRejected(response["rejected"])

    sections = tuple(Section(*section) for section in response["sections"])
    if before_chunking is not None:
        before_chunking()
    return ParsedUpload(kind, sha256(payload).hexdigest(), source_notice, sections, tuple(iter_chunks(sections)))


def run_worker(command, payload, seconds):
    try:
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            # On Windows, communicate writes stdin synchronously before checking its
            # timeout. Wait outside the pipe exchange so a blocked writer can be killed.
            with ThreadPoolExecutor(max_workers=1) as executor:
                exchange = executor.submit(process.communicate, payload)
                try:
                    output, _ = exchange.result(timeout=seconds)
                finally:
                    if not exchange.done():
                        process.kill()
            if process.returncode:
                raise UploadRejected("parser_failed")
            return output
    except TimeoutError:
        raise UploadRejected("parser_timeout") from None
    except OSError:
        raise UploadRejected("parser_unavailable") from None


def decode_upload(payload):
    prefix = payload.removeprefix(b"\xef\xbb\xbf").lstrip(b" \t\r\n")
    if prefix.startswith(BINARY_PREFIXES) or re.match(rb"BZh[1-9]", prefix):
        raise UploadRejected("unsupported_type")
    if payload[257:263] in {b"ustar\x00", b"ustar "}:
        raise UploadRejected("unsupported_type")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeError:
        raise UploadRejected("invalid_encoding") from None
    if NON_TEXT_CHARACTERS.search(text):
        raise UploadRejected("binary_content")
    return normalize_newlines(text)


def normalize_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


class Extraction:
    def __init__(self, limits):
        self.limits = limits
        self.characters = 0
        self.chunk_count = 0
        self.sections = []
        self.anchors = set()
        self.anchor = ""
        self.heading = []
        self.content = []
        self.has_content = False

    def append(self, text, *, heading=False):
        self.characters += len(text)
        if self.characters > self.limits.max_characters:
            raise UploadRejected("extracted_size")
        if text:
            (self.heading if heading else self.content).append(text)
            if not heading and not self.has_content and text.strip():
                self.has_content = True

    def line_break(self):
        if self.content and not self.content[-1].endswith("\n"):
            self.append("\n")

    def set_anchor(self, anchor):
        self.anchor = anchor
        self.anchors.add(anchor)

    def flush(self):
        heading = "".join(self.heading).strip()
        content = "".join(self.content).strip("\n")
        if self.anchor or heading or self.has_content:
            searchable = content if self.has_content else heading
            chunks = (len(searchable) + CHUNK_CHARACTERS - 1) // CHUNK_CHARACTERS
            if len(self.sections) >= self.limits.max_chunks or self.chunk_count + chunks > self.limits.max_chunks:
                raise UploadRejected("chunk_limit")
            self.chunk_count += chunks
            self.sections.append((self.anchor, heading, content))
        self.anchor = ""
        self.heading.clear()
        self.content.clear()
        self.has_content = False

    def finish(self):
        self.flush()
        if not self.chunk_count:
            raise UploadRejected("empty_content")
        sections = []
        for ordinal, (anchor, heading, content) in enumerate(self.sections):
            if not anchor:
                anchor = f"section-{ordinal}"
                while anchor in self.anchors:
                    anchor += "-"
            sections.append((anchor, heading, content))
        return sections


def iter_chunks(sections):
    for ordinal, section in enumerate(sections):
        text = section.content if section.content.strip() else section.heading
        for start in range(0, len(text), CHUNK_CHARACTERS):
            yield Chunk(ordinal, text[start:start + CHUNK_CHARACTERS])


class InertHTML(HTMLParser):
    CDATA_CONTENT_ELEMENTS = SUPPRESSED_RAW_TEXT

    def __init__(self, extraction):
        super().__init__()
        self.extraction = extraction
        self.suppressed = []
        self.heading = None

    def handle_starttag(self, tag, attrs):
        if self.suppressed == ["head"] and tag not in HEAD_ELEMENTS:
            self.suppressed.pop()
        if tag in SUPPRESSED:
            if len(self.suppressed) >= MAX_SUPPRESSED_DEPTH:
                raise UploadRejected("html_complexity")
            self.suppressed.append(tag)
        if self.suppressed:
            return
        attributes = dict(reversed(attrs))
        anchor = attributes.get("id") or (attributes.get("name") if tag == "a" else None)
        out = self.extraction
        if (not anchor or len(anchor) > MAX_ANCHOR_CHARACTERS or not anchor.isprintable()
                or any(char.isspace() for char in anchor) or anchor in out.anchors):
            anchor = None
        if tag in HEADINGS:
            if out.heading or out.has_content or (anchor and out.anchor):
                out.flush()
            if anchor:
                out.set_anchor(anchor)
            self.heading = tag
        elif anchor:
            if not self.heading:
                out.flush()
            if not out.anchor:
                out.set_anchor(anchor)
        if tag in BLOCKS and not self.heading:
            out.line_break()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        # HTML ignores the self-closing slash on these non-void elements.
        if tag in SUPPRESSED and FOREIGN_ELEMENTS.isdisjoint(self.suppressed):
            if tag in self.CDATA_CONTENT_ELEMENTS:
                self.set_cdata_mode(tag)
        else:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.suppressed:
            if tag == self.suppressed[-1]:
                self.suppressed.pop()
            return
        if tag == self.heading:
            self.heading = None
        if tag in BLOCKS and not self.heading:
            self.extraction.line_break()

    def handle_comment(self, data):
        # A parser may deliver a completed comment during feed or when closing.
        # Enforce the same limit even once the pending-markup buffer is empty.
        if len(data) > MAX_HTML_BUFFER:
            raise UploadRejected("html_complexity")

    def handle_data(self, data):
        if self.suppressed == ["head"] and data.strip():
            self.suppressed.pop()
        if not self.suppressed:
            # Character references can introduce newlines or controls after decoding.
            text = normalize_newlines(data).replace("\f", " ")
            text = NON_TEXT_CHARACTERS.sub("\ufffd", text)
            self.extraction.append(text, heading=self.heading is not None)


def extract_html(text, extraction):
    parser = InertHTML(extraction)
    try:
        for start in range(0, len(text), HTML_FEED_CHARACTERS):
            parser.feed(text[start:start + HTML_FEED_CHARACTERS])
            # Newer CPython defers some feed chunks in a separate queue while
            # waiting for a complete token. Older versions only have rawdata.
            pending = len(parser.rawdata) + getattr(parser, "_pending_len", 0)
            if pending > MAX_HTML_BUFFER:
                raise UploadRejected("html_complexity")
        parser.close()
    except (AssertionError, ValueError):
        raise UploadRejected("invalid_html") from None


def extract_markdown(text, out):
    lines = (match[0] for match in MARKDOWN_LINE.finditer(text))
    line = next(lines, None)
    fence = ""
    while line is not None:
        following = next(lines, None)
        body = line.rstrip("\n")
        marker = FENCE.match(body)
        if fence:
            out.append(line)
            if marker and marker[1].startswith(fence) and not body[marker.end():].strip():
                fence = ""
        elif marker and (marker[1][0] == "~" or "`" not in body[marker.end():]):
            fence = marker[1]
            out.append(line)
        elif heading := ATX_HEADING.match(body):
            out.flush()
            title = body[heading.end():].rstrip()
            prefix = title.rstrip("#")
            if not prefix or prefix[-1].isspace():
                title = prefix.rstrip()
            out.append(title, heading=True)
        elif (following and body.strip() and not body.startswith((" ", "\t", "<", ">"))
              and SETEXT.fullmatch(following.rstrip("\n"))):
            out.flush()
            out.append(body, heading=True)
            following = next(lines, None)
        else:
            out.append(line)
        line = following


def worker(kind, limits):
    try:
        payload = sys.stdin.buffer.read(limits.max_bytes + 1)
        if not 0 < len(payload) <= limits.max_bytes:
            raise UploadRejected("upload_size")
        extraction = Extraction(limits)
        text = decode_upload(payload)
        if kind == "html":
            extract_html(text, extraction)
        elif kind == "markdown":
            extract_markdown(text, extraction)
        else:
            extraction.append(text)
        response = {"sections": extraction.finish()}
    except UploadRejected as exc:
        response = {"rejected": str(exc)}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    worker(sys.argv[1], ParseLimits(*(int(value) for value in sys.argv[2:])))
