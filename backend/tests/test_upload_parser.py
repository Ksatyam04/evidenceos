from hashlib import sha256
from pathlib import Path
import sys
from time import monotonic
import unittest

from backend.app.upload_parser import (
    CHUNK_CHARACTERS, CHUNKER_REVISION, MAX_BYTES, MAX_CHARACTERS, MAX_CHUNKS,
    MAX_HTML_BUFFER, MAX_SUPPRESSED_DEPTH, PARSER_REVISION, Extraction, InertHTML, ParseLimits,
    UploadRejected, parse_upload, run_worker,
)


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "documents"
NOTICE = "Original synthetic EvidenceOS fixture."


class UploadParserTests(unittest.TestCase):
    def parse(self, name, payload=None, **options):
        if payload is None:
            payload = (FIXTURES / name).read_bytes()
        return parse_upload(name, payload, **({"source_notice": NOTICE, "rights_confirmed": True} | options))

    def assert_rejected(self, code, name, payload, **options):
        with self.assertRaises(UploadRejected) as caught:
            self.parse(name, payload, **options)
        self.assertEqual(str(caught.exception), code)

    def test_html_preserves_heading_text_code_and_real_anchors(self):
        result = self.parse("guide.html")
        self.assertEqual(result.format, "html")
        self.assertEqual([(s.heading, s.anchor) for s in result.sections], [
            ("Service guide", "START"), ("Check status", "COMMAND"), ("Local defaults", "section-2"),
        ])
        self.assertEqual([chunk.section_ordinal for chunk in result.chunks], [0, 1, 2])
        self.assertEqual(result.sections[0].content, "Wait for ready & continue.")
        self.assertIn("status --quiet\n  echo ready < 2", result.sections[1].content)

    def test_markdown_preserves_headings_and_keeps_code_literal(self):
        result = self.parse("guide.md")
        self.assertEqual(result.format, "markdown")
        self.assertEqual([s.heading for s in result.sections], ["Service guide", "Check status", "Local defaults"])
        self.assertIn("café", result.sections[0].content)
        self.assertIn("```text\n# this is a command comment\n  status --quiet\n```", result.sections[1].content)
        self.assertIn("    # indented code", result.sections[2].content)

    def test_text_stays_literal_and_provenance_hashes_original_bytes(self):
        payload = b"\xef\xbb\xbf" + (FIXTURES / "guide.txt").read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
        result = self.parse("Résumé.TXT", payload)
        self.assertEqual(result.format, "text")
        self.assertEqual(result.sections[0].content,
                         "Résumé of the synthetic service.\n  status --quiet\n<example>is literal text</example>")
        self.assertEqual(result.source_sha256, sha256(payload).hexdigest())
        self.assertEqual((result.parser_revision, result.chunker_revision), (PARSER_REVISION, CHUNKER_REVISION))
        self.assertEqual(result.source_notice, NOTICE)
        self.assertFalse(result.truncated)
        self.assertEqual(result, self.parse("other.txt", payload))

    def test_html_discards_active_elements_and_resource_attributes(self):
        result = self.parse("untrusted.html")
        text = "\n".join(section.content for section in result.sections)
        self.assertIn("Visible link label", text)
        self.assertIn("<script>Literal tag example</script> &fixture;", text)
        self.assertEqual(result.sections[0].heading, "Visible guide")
        for discarded in ("STYLE_MARKER", "SCRIPT_MARKER", "FRAME_MARKER", "SELF_CLOSING_MARKER",
                          "FALLBACK_MARKER", "OBJECT_MARKER", "FOREIGN_MARKER", "TEMPLATE_MARKER",
                          "IMAGE_MARKER", "event-marker", "assets.invalid", "file://"):
            self.assertNotIn(discarded, text)
        self.assertEqual([section.anchor for section in result.sections], ["guide", "section-0"])
        self.assertIn("Duplicate anchor", text)
        self.assertEqual(self.parse("example.html", b"<p>Visible text</p><iframe>Discarded").sections[0].content,
                         "Visible text")

    def test_generated_anchors_do_not_displace_real_anchors(self):
        result = self.parse("example.html", b"<h1>Intro</h1><h2 id='section-0'>Real anchor</h2>")
        self.assertEqual([section.anchor for section in result.sections], ["section-0-", "section-0"])

    def test_html_preserves_unicode_and_first_anchor_attributes(self):
        result = self.parse("guide.html", (
            "<h1 id='données' id='ignored'>Guide</h1>"
            "<h2 id='c++/notes'>Notes</h2>"
            "<h3 id='two words'>Details</h3>"
        ).encode())
        self.assertEqual([section.anchor for section in result.sections], ["données", "c++/notes", "section-2"])

    def test_html_recovers_visible_content_with_optional_head_end(self):
        result = self.parse("guide.html", b"<head><title>Hidden</title><meta charset=utf-8><h1>Visible</h1>")
        self.assertEqual([(section.heading, section.content) for section in result.sections], [("Visible", "")])

    def test_html_normalizes_controls_introduced_by_character_references(self):
        result = self.parse("guide.html", b"<pre>first&#13;&#10;second&#12;third&#129;</pre>")
        self.assertEqual(result.sections[0].content, "first\nsecond third\ufffd")

    def test_markdown_html_and_resources_remain_literal_text(self):
        result = self.parse("untrusted.md")
        self.assertEqual(result.sections[0].content, (FIXTURES / "untrusted.md").read_text(encoding="utf-8")
                         .split("\n\n", 1)[1].strip("\n"))

    def test_refuses_traversal_windows_devices_and_other_unsafe_names(self):
        for name in ("../guide.txt", r"nested\guide.md", "/guide.html", r"C:guide.txt", "guide.txt:stream",
                     r"\\host\share\guide.html", "CON.guide.txt", "lpt¹.txt", "AUX .txt", "guide.md.",
                     " guide.txt", "guide\x00.txt", "nested／guide.md", "%2e%2e%2fguide.md", "x" * 256 + ".txt"):
            with self.subTest(name=name):
                self.assert_rejected("unsafe_filename", name, b"synthetic text")
        for name in ("guide", "guide.pdf", "guide.zip", "guide.exe"):
            with self.subTest(name=name):
                self.assert_rejected("unsupported_type", name, b"synthetic text")

    def test_refuses_disguised_formats_and_invalid_text_encodings(self):
        for payload in (b"%PDF-1.7\nFake header", b"\xef\xbb\xbf\n%PDF-1.7", b"PK\x03\x04", b"\x1f\x8b",
                        b"\x7fELF", b"BZh9", b"GIF89a", b"!<arch>\n", b"!<thin>\n",
                        b"a" * 257 + b"ustar\x00"):
            with self.subTest(prefix=payload[:10]):
                self.assert_rejected("unsupported_type", "guide.txt", payload)
        for payload in (b"\xffbad", "plain".encode("utf-16"), b"truncated\xe2\x82"):
            with self.subTest(payload=payload):
                self.assert_rejected("invalid_encoding", "guide.md", payload)
        for payload in (b"MZ\x00\x01", b"plain\x00hidden", b"plain\x1bhidden", "plain\u0085hidden".encode()):
            with self.subTest(payload=payload):
                self.assert_rejected("binary_content", "guide.html", payload)

    def test_requires_rights_and_notice_and_rejects_empty_extraction(self):
        for options in ({"rights_confirmed": False}, {"rights_confirmed": 1}, {"source_notice": None},
                        {"source_notice": " "}, {"source_notice": "a" * 4001},
                        {"source_notice": "invalid\x00notice"}, {"source_notice": "\ud800"}):
            with self.subTest(options=list(options)):
                self.assert_rejected("rights_required", "guide.txt", b"content", **options)
        self.assert_rejected("upload_size", "guide.txt", b"")
        self.assert_rejected("empty_content", "guide.txt", b" \t\n")
        self.assert_rejected("empty_content", "guide.html", b"<!-- synthetic --><script>hidden</script>")

    def test_enforces_default_byte_limit_independent_of_extraction(self):
        visible = b"<p>Visible content</p>"
        padding = b"<!--" + b"x" * 4096 + b"-->"
        count, remainder = divmod(MAX_BYTES - len(visible), len(padding))
        payload = padding * count + b" " * remainder + visible
        self.assertEqual(len(payload), MAX_BYTES)
        self.assertEqual(self.parse("maximum.html", payload).sections[0].content.strip(), "Visible content")
        self.assert_rejected("upload_size", "maximum.html", payload + b"x")

    def test_bounds_decoded_characters_and_preserves_chunks(self):
        limit = ParseLimits(max_characters=4)
        self.assertEqual(self.parse("guide.txt", "éééé".encode(), limits=limit).sections[0].content, "éééé")
        self.assert_rejected("extracted_size", "guide.txt", "ééééé".encode(), limits=limit)
        self.assert_rejected("extracted_size", "guide.html", b"<h1>&amp;&amp;&amp;</h1><p>xy</p>", limits=limit)
        payload = b"z" * MAX_CHARACTERS
        result = self.parse("guide.txt", payload)
        self.assertEqual(len(result.chunks), MAX_CHARACTERS // CHUNK_CHARACTERS)
        self.assertEqual("".join(chunk.content for chunk in result.chunks).encode(), payload)
        self.assert_rejected("extracted_size", "guide.txt", payload + b"z")

    def test_enforces_chunk_and_structural_record_limits(self):
        section = b"<h2>Section</h2><p>Text</p>"
        payload = section * MAX_CHUNKS
        result = self.parse("many.htm", payload)
        self.assertEqual(len(result.sections), MAX_CHUNKS)
        self.assertEqual(len(result.chunks), MAX_CHUNKS)
        self.assert_rejected("chunk_limit", "many.htm", payload + section)
        self.assert_rejected("chunk_limit", "guide.txt", b"a" * (CHUNK_CHARACTERS + 1),
                             limits=ParseLimits(max_chunks=1))
        self.assert_rejected("chunk_limit", "guide.html", b"<a id='one'></a><a id='two'></a>readable",
                             limits=ParseLimits(max_chunks=1))

    def test_bounds_html_token_buffer_and_suppressed_nesting(self):
        self.assert_rejected("html_complexity", "guide.html", b"<!--" + b"x" * (MAX_HTML_BUFFER + 8192))
        self.assert_rejected("html_complexity", "guide.html", b"<template>" * (MAX_SUPPRESSED_DEPTH + 1))

    def test_bounds_comments_delivered_as_single_tokens(self):
        parser = InertHTML(Extraction(ParseLimits()))
        parser.handle_comment("x" * MAX_HTML_BUFFER)
        with self.assertRaisesRegex(UploadRejected, "^html_complexity$"):
            parser.handle_comment("x" * (MAX_HTML_BUFFER + 1))

    def test_worker_timeout_rejects_and_next_parse_succeeds(self):
        payload = b"<h1>Heading</h1><p>Text</p>" * MAX_CHUNKS
        self.assert_rejected("parser_timeout", "guide.html", payload, limits=ParseLimits(seconds=0.001))
        self.assertEqual(self.parse("guide.txt", b"a fresh parse").sections[0].content, "a fresh parse")

    def test_worker_timeout_covers_blocked_input_pipe(self):
        command = [sys.executable, "-I", "-S", "-c", "import time; time.sleep(8)"]
        started = monotonic()
        with self.assertRaisesRegex(UploadRejected, "^parser_timeout$"):
            run_worker(command, b"x" * (1024 * 1024), seconds=0.2)
        self.assertLess(monotonic() - started, 4)

    def test_configuration_can_only_tighten_product_limits(self):
        limit = ParseLimits(max_bytes=4)
        self.assertEqual(self.parse("guide.txt", b"1234", limits=limit).sections[0].content, "1234")
        self.assert_rejected("upload_size", "guide.txt", b"12345", limits=limit)
        for options in ({"max_bytes": MAX_BYTES + 1}, {"max_characters": 0}, {"max_chunks": True},
                        {"seconds": float("nan")}, {"seconds": 61}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                ParseLimits(**options)
