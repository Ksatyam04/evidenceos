import unittest

from scripts.model_trial import CONTEXT, MAX_TOKENS, TrialError, completion_metrics


class CompletionMetricsTests(unittest.TestCase):
    def response(self):
        return {
            "choices": [{"message": {"content": " amber "}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 2},
            "timings": {"cache_n": 0, "predicted_n": 2, "prompt_ms": 10.0, "predicted_ms": 20.0},
        }

    def test_records_scoring_without_retaining_generated_text(self):
        response = self.response()
        matching = completion_metrics(response, "amber")
        unsupported = completion_metrics(response, "UNKNOWN")
        self.assertTrue(matching["valid_one_word"])
        self.assertTrue(matching["matches_expected"])
        self.assertTrue(unsupported["expected_abstention"])
        self.assertFalse(unsupported["matches_expected"])
        self.assertNotIn("amber", str(matching))

    def test_rejects_unmeasured_or_out_of_budget_completions(self):
        for section, field, bad_value in (
            ("usage", "completion_tokens", MAX_TOKENS + 1),
            ("usage", "prompt_tokens", CONTEXT),
            ("timings", "cache_n", 12),
            ("timings", "predicted_n", 0),
            ("timings", "predicted_ms", float("nan")),
        ):
            with self.subTest(field=field):
                response = self.response()
                response[section][field] = bad_value
                with self.assertRaises(TrialError):
                    completion_metrics(response, "amber")

    def test_rejects_blank_output_even_with_positive_token_usage(self):
        response = self.response()
        response["choices"][0]["message"]["content"] = " "
        with self.assertRaises(TrialError):
            completion_metrics(response, "amber")
