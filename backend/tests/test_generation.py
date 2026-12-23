import json
import unittest
from unittest.mock import Mock, patch

from backend.app.generation import Generation
from backend.app.workspace import WorkspaceError
from scripts.generation_runtime import pinned_completion


class GenerationTest(unittest.TestCase):
    hit = {"chunk_id": "chunk-a", "document_version_id": "version-a", "passage": "The relay is amber."}
    scope = {"version-a": "v1", "version-b": "v2"}
    pair = ["version-a", "version-b"]

    def generate(self, outputs, use_tool, *, tools=True):
        complete = Mock(side_effect=[(json.dumps(output), {}) for output in outputs])
        result = Generation(complete, {"mode": "fixture"}).run(
            "What color is the relay?", [self.hit], self.scope, self.pair, tools, use_tool,
        )
        return result, complete.call_count

    def test_three_calls_max_and_one_repair_across_workflow(self):
        use_tool = Mock(return_value=({}, [self.hit]))
        result, requests = self.generate([
            {"actions": ["search"] * 4}, {"actions": ["search", "fetch:1", "compare:1:2"]},
            {"choice": 99},
        ], use_tool)
        self.assertEqual(use_tool.call_count, 3)
        self.assertEqual(requests, 3)
        self.assertEqual(result["metrics"]["stop_reason"], "malformed_output")
        self.assertEqual(result["disposition"], "failed")
        self.assertEqual(result["quotes"], [])

    def test_unlisted_fetch_and_untrusted_actions_execute_nothing(self):
        for action in ("fetch:2", "compare:1:3", "fetch:https://example.invalid", "confirm"):
            with self.subTest(action=action):
                use_tool = Mock()
                result, requests = self.generate([{"actions": [action]}] * 2, use_tool)
                use_tool.assert_not_called()
                self.assertEqual(requests, 2)
                self.assertEqual(result["traces"], [])
                self.assertEqual(result["disposition"], "failed")

    def test_proposal_stops_tool_execution_and_requires_cited_evidence(self):
        use_tool = Mock(return_value=({}, []))
        result, _ = self.generate([{"actions": ["propose", "search"]}, {"choice": "none"}], use_tool)
        use_tool.assert_called_once_with("propose")
        self.assertFalse(result["proposal_requested"])
        self.assertEqual(result["traces"][0]["decision"], "rejected")
        self.assertEqual(result["disposition"], "abstained")

    def test_selection_uses_exact_stored_text(self):
        use_tool = Mock()
        result, _ = self.generate([{"choice": "1"}], use_tool, tools=False)
        use_tool.assert_not_called()
        self.assertEqual(result["quotes"], [{"chunk_id": "chunk-a", "quote": "The relay is amber."}])

    def test_long_first_hit_cannot_exclude_later_ranked_chunks(self):
        first = {**self.hit, "passage": " ".join(f"Unrelated detail {n}." for n in range(12))}
        second = {"chunk_id": "chunk-b", "document_version_id": "version-b", "passage": "The relay is blue."}
        complete = Mock(return_value=('{"choice":"2"}', {}))
        result = Generation(complete, {}).run(
            "What color is the relay in v2?", [first, second], self.scope, self.pair, False, Mock(),
        )
        prompt = json.loads(complete.call_args.args[0][1]["content"])
        self.assertEqual(len(prompt["quotes"]), 8)
        self.assertEqual(prompt["quotes"]["2"], {"version": "v2", "quote": "The relay is blue."})
        self.assertEqual(result["quotes"], [{"chunk_id": "chunk-b", "quote": "The relay is blue."}])


class LocalCompletionTest(unittest.TestCase):
    @patch("scripts.generation_runtime.request_json", side_effect=TimeoutError("private request data"))
    def test_timeout_returns_bounded_service_error(self, _request):
        with self.assertRaises(WorkspaceError) as caught:
            pinned_completion("synthetic-key", [], {}, {})
        self.assertEqual(caught.exception.code, "model_unavailable")
        self.assertEqual(caught.exception.detail, "Local inference exceeded its request deadline.")

    @patch("scripts.generation_runtime.request_json", side_effect=ConnectionResetError("private request data"))
    def test_watchdog_returns_sanitized_service_error(self, _request):
        with self.assertRaises(WorkspaceError) as caught:
            pinned_completion("synthetic-key", [], {}, {"stop_reason": "private runtime data"})
        self.assertEqual(caught.exception.code, "model_unavailable")
        self.assertEqual(caught.exception.detail,
                         "The local generation watchdog stopped the runtime under its resource limits.")
