"""Isolated, checked-in fixture inputs for the foundation worker."""

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import tempfile


REVISION = "foundation-fixtures-v1"
MAX_BYTES = 10 * 1024 * 1024
MAX_JOB_BYTES = 64 * 1024
ROLES = frozenset({"owner", "editor", "viewer"})


class FixtureError(Exception):
    pass


def validate_text(payload):
    """The byte-level check used by the fixture worker."""
    if not payload or len(payload) > MAX_BYTES:
        raise FixtureError("invalid_size")
    try:
        text = payload.decode("utf-8")
    except UnicodeError:
        raise FixtureError("invalid_encoding") from None
    if "\x00" in text:
        raise FixtureError("invalid_text")
    return text


def allows_fixture_action(membership, tenant, *, write):
    """Exercise the membership contract on fixture data without granting API access."""
    roles = ROLES - {"viewer"} if write else ROLES
    return (
        membership["tenant"] == tenant
        and membership["active"] is True
        and membership["role"] in roles
    )


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as output:
        temporary_path = Path(output.name)
        try:
            json.dump(value, output, indent=2, sort_keys=True)
            output.write("\n")
            output.close()
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)


def fixture_job(source):
    raw = source.read_bytes()
    return {
        "revision": REVISION,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "cases": json.loads(raw),
    }


def seed(source, directory):
    job = fixture_job(source)
    write_json(directory / "job.json", job)
    return job["source_sha256"]


def observed_result(case):
    if case["kind"] == "membership":
        allowed = allows_fixture_action(case["membership"], case["tenant"], write=case["write"])
        return "allowed" if allowed else "denied"
    if case["kind"] != "text":
        raise FixtureError("unknown fixture kind")
    try:
        payload = base64.b64decode(case["bytes_base64"], validate=True)
    except (ValueError, binascii.Error):
        raise FixtureError("invalid fixture base64") from None
    try:
        return hashlib.sha256(validate_text(payload).encode("utf-8")).hexdigest()
    except FixtureError as exc:
        return str(exc)


def process(source, directory):
    job_path = directory / "job.json"
    try:
        # Match exact fixture data before processing any case. The worker only
        # accepts the repository's synthetic inputs and never reads upload paths.
        with job_path.open("rb") as queued:
            encoded = queued.read(MAX_JOB_BYTES + 1)
        if len(encoded) > MAX_JOB_BYTES:
            raise FixtureError("fixture job exceeds size limit; run seed again")
        job = json.loads(encoded)
    except FileNotFoundError:
        raise FixtureError("fixture job missing; run seed first") from None
    except (UnicodeError, ValueError):
        raise FixtureError("fixture job invalid; run seed again") from None
    expected_job = fixture_job(source)
    if json.dumps(job, sort_keys=True) != json.dumps(expected_job, sort_keys=True):
        raise FixtureError("fixture job differs from checked-in inputs; run seed again")
    results = []
    for case in job["cases"]:
        actual = observed_result(case)
        results.append({"id": case["id"], "expected": case["expected"], "actual": actual})
    if not results or len({case["id"] for case in results}) != len(results):
        raise FixtureError("fixture cases must have distinct IDs")
    report = {
        "mode": "synthetic_fixture",
        "revision": REVISION,
        "source_sha256": job["source_sha256"],
        "results": results,
        "passed": all(case["actual"] == case["expected"] for case in results),
    }
    write_json(directory / "report.json", report)
    if not report["passed"]:
        raise FixtureError("fixture expectations failed; see report.json")
    return len(results)
