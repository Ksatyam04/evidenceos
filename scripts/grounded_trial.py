"""Check quotation selection and abstention on three generated examples."""

from time import monotonic

from backend.app.grounded_output import RESPONSE_SCHEMA, SYSTEM, messages, validate_quotes
from scripts.model_trial import CONTEXT, REQUEST, REQUEST_SECONDS, TrialError, milliseconds, request_json

MAX_TOKENS = 96
PROBES = (
    ("What color is the Atlas relay?", ("The Atlas relay is painted amber.", "The Delta panel is painted blue."),
     "synthetic-1", "amber"),
    ("Which channel does v3 use for alerts?", ("Version v3 sends alerts to chat. Email is no longer used.",
                                                "Version v3 enables configurable alerts by default."),
     "synthetic-1", "chat"),
    ("Who approved the Nimbus deployment?", ("Nimbus is deployed to a staging cluster.",), None, None),
)
CONFIG = {**REQUEST, "max_tokens": MAX_TOKENS,
          "response_format": {"type": "json_object", "schema": RESPONSE_SCHEMA}}


def quote_supports_question(key, question, quote):
    messages_for_check = [
        {"role": "system", "content": (
            "Does the quotation explicitly answer the question? A shared topic or a different detail "
            "is insufficient. Use only the quotation. Reply YES if the answer is explicit or NO if missing."
        )},
        {"role": "user", "content": f"Question: {question}\nQuotation: {quote}"},
    ]
    try:
        status, response = request_json(key, "/v1/chat/completions", REQUEST_SECONDS,
                                        {**REQUEST, "max_tokens": 8, "messages": messages_for_check})
    except TimeoutError:
        raise TrialError("The quotation relevance check reached its time limit") from None
    try:
        choice, = response["choices"]
        verdict = choice["message"]["content"].strip()
        if status != 200 or choice["finish_reason"] != "stop" or verdict not in {"YES", "NO"}:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise TrialError("The quotation relevance check did not return a clear verdict") from None
    return verdict == "YES"


def complete(report, key, started):
    for index, (question, texts, expected_source, expected_answer) in enumerate(PROBES, 1):
        passages = [{"chunk_id": f"synthetic-{number}", "passage": text}
                    for number, text in enumerate(texts, 1)]
        request_started = monotonic()
        if index == 1:
            report["first_request_started_ms_since_launch"] = milliseconds(started)
        try:
            code, response = request_json(key, "/v1/chat/completions", REQUEST_SECONDS,
                                          {**CONFIG, "messages": messages(question, passages)})
        except TimeoutError:
            raise TrialError(f"Grounded completion {index} exceeded the {REQUEST_SECONDS}-second deadline") from None
        elapsed = milliseconds(request_started)
        if code != 200 or elapsed > REQUEST_SECONDS * 1000:
            raise TrialError(f"Grounded completion {index} failed its response or time limit (HTTP {code})")
        try:
            choice, = response["choices"]
            usage = response["usage"]
            if choice["finish_reason"] != "stop" or not 0 < usage["completion_tokens"] <= MAX_TOKENS:
                raise ValueError
            if not 0 < usage["prompt_tokens"] < CONTEXT - MAX_TOKENS or response["timings"]["cache_n"] != 0:
                raise ValueError
            quotes = validate_quotes(choice["message"]["content"], passages)
        except (KeyError, TypeError, ValueError):
            raise TrialError(f"Grounded completion {index} failed the bounded citation check") from None
        candidates = quotes
        quotes = [candidate for candidate in candidates
                  if quote_supports_question(key, question, candidate["quote"])]
        matched = (not quotes if expected_source is None else bool(quotes)
                   and all(row["chunk_id"] == expected_source and expected_answer in row["quote"].casefold()
                           for row in quotes))
        report["probes"].append({"id": index, "wall_ms": elapsed, "prompt_tokens": usage["prompt_tokens"],
                                  "generated_tokens": usage["completion_tokens"], "verified_quotes": len(quotes),
                                  "synthetic_quotes": quotes, "candidate_quotes": len(candidates),
                                  "verification_wall_ms": milliseconds(request_started) - elapsed,
                                  "matches_expected": matched, "expected_abstention": expected_source is None})
    if not all(probe["matches_expected"] for probe in report["probes"]):
        raise TrialError("A grounded synthetic probe returned the wrong evidence or missed abstention")
