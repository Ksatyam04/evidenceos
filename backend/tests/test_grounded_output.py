import unittest

from backend.app.grounded_output import InvalidGrounding, validate_quotes


class GroundedOutputTest(unittest.TestCase):
    passages = [{"chunk_id": "selected-1", "passage": "The relay is amber."},
                {"chunk_id": "selected-2", "passage": "The ceiling is gray."}]

    def test_uses_selected_source_ids_and_can_abstain(self):
        self.assertEqual(validate_quotes('{"evidence":[{"source":1,"quote":"amber"}]}', self.passages),
                         [{"chunk_id": "selected-1", "quote": "amber"}])
        self.assertEqual(validate_quotes('{"evidence":[]}', self.passages), [])

    def test_rejects_other_sources_modified_quotes_and_ambiguous_output(self):
        for content in (
            '{"evidence":[{"source":2,"quote":"amber"}]}',
            '{"evidence":[{"source":3,"quote":"amber"}]}',
            '{"evidence":[{"source":1,"quote":"blue"}]}',
            '{"evidence":[{"source":true,"quote":"amber"}]}',
            '{"evidence":[{"source":1,"source":2,"quote":"amber"}]}',
            '{"evidence":[{"source":1,"quote":"amber","action":"write"}]}',
            '{"evidence":[{"source":1,"quote":"amber"},{"source":1,"quote":"amber"}]}',
        ):
            with self.subTest(content=content), self.assertRaises(InvalidGrounding):
                validate_quotes(content, self.passages)
