import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from httpx import ASGITransport, AsyncClient

from backend.app import fixtures
from backend.app.main import app
from scripts.foundation import CACHE, SOURCE
from scripts.project import ROOT, ProbeError, database_connection


class FixtureTests(unittest.TestCase):
    def setUp(self):
        CACHE.mkdir(exist_ok=True)
        directory = self.enterContext(TemporaryDirectory(prefix="unit-", dir=CACHE))
        self.directory = Path(directory)

    def test_fixture_report_records_expected_and_observed_with_provenance(self):
        source_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        self.assertEqual(fixtures.seed(SOURCE, self.directory), source_hash)
        cases = json.loads(SOURCE.read_bytes())
        self.assertEqual(fixtures.process(SOURCE, self.directory), len(cases))

        report = json.loads((self.directory / "report.json").read_bytes())
        self.assertEqual(report["source_sha256"], source_hash)
        self.assertEqual(report["mode"], "synthetic_fixture")
        self.assertTrue(report["passed"])
        self.assertEqual({case["id"]: case["actual"] for case in report["results"]},
                         {case["id"]: case["expected"] for case in cases})

    def test_worker_requires_a_seed(self):
        with self.assertRaisesRegex(fixtures.FixtureError, "job missing"):
            fixtures.process(SOURCE, self.directory)

    def test_worker_rejects_tampered_or_oversized_jobs(self):
        fixtures.seed(SOURCE, self.directory)
        path = self.directory / "job.json"
        job = json.loads(path.read_bytes())
        job["cases"][3]["membership"]["active"] = 1
        fixtures.write_json(path, job)
        with self.assertRaisesRegex(fixtures.FixtureError, "differs from checked-in inputs"):
            fixtures.process(SOURCE, self.directory)

        path.write_bytes(b" " * (fixtures.MAX_JOB_BYTES + 1))
        with self.assertRaisesRegex(fixtures.FixtureError, "exceeds size limit"):
            fixtures.process(SOURCE, self.directory)
        self.assertFalse((self.directory / "report.json").exists())

    def test_mismatched_observation_is_reported_as_failure(self):
        source = self.directory / "failing-source.json"
        case = json.loads(SOURCE.read_bytes())[0]
        case["expected"] = "deliberate mismatch"
        fixtures.write_json(source, [case])
        fixtures.seed(source, self.directory)
        with self.assertRaisesRegex(fixtures.FixtureError, "expectations failed"):
            fixtures.process(source, self.directory)
        report = json.loads((self.directory / "report.json").read_bytes())
        self.assertFalse(report["passed"])
        self.assertNotEqual(report["results"][0]["actual"], report["results"][0]["expected"])

    def test_text_size_bounds(self):
        self.assertEqual(len(fixtures.validate_text(b"a" * fixtures.MAX_BYTES)), fixtures.MAX_BYTES)
        for payload in (b"", b"a" * (fixtures.MAX_BYTES + 1)):
            with self.subTest(size=len(payload)), self.assertRaisesRegex(fixtures.FixtureError, "invalid_size"):
                fixtures.validate_text(payload)

    def test_membership_is_checked_separately_from_database_connectivity(self):
        viewer = {"tenant": "fixture-a", "active": True, "role": "viewer"}
        editor = {**viewer, "role": "editor"}
        self.assertTrue(fixtures.allows_fixture_action(viewer, "fixture-a", write=False))
        self.assertFalse(fixtures.allows_fixture_action(viewer, "fixture-a", write=True))
        self.assertTrue(fixtures.allows_fixture_action(editor, "fixture-a", write=True))
        self.assertFalse(fixtures.allows_fixture_action(editor, "fixture-b", write=False))
        self.assertFalse(fixtures.allows_fixture_action({**editor, "active": False}, "fixture-a", write=True))
        self.assertFalse(fixtures.allows_fixture_action({**editor, "role": "unknown"}, "fixture-a", write=False))


class ApiContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1",
        ))

    @patch("backend.app.main.runtime_database", side_effect=ProbeError("internal diagnostic"))
    async def test_liveness_and_unavailable_prerequisite(self, db):
        live = await self.client.get("/health/live")
        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.json(), {"status": "ok"})
        self.assertEqual(live.headers["cache-control"], "no-store")
        db.assert_not_called()

        ready = await self.client.get("/health/ready")
        self.assert_problem(ready, 503, "database_unavailable")
        self.assertNotIn("internal diagnostic", ready.text)
        db.assert_called_once()

    @patch("backend.app.main.runtime_database")
    async def test_readiness_rechecks_runtime_on_each_request(self, db):
        db.side_effect = [{}, ProbeError("service unavailable")]
        ready = await self.client.get("/health/ready")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.headers["cache-control"], "no-store")
        self.assertEqual(ready.json(), {"status": "ok"})
        self.assert_problem(await self.client.get("/health/ready"), 503, "database_unavailable")
        self.assertEqual(db.call_count, 2)

    async def test_health_contract_and_unauthenticated_workspace(self):
        self.assert_problem(await self.client.get("/api/v1/me"), 401, "session_required")
        self.assert_problem(await self.client.get("/api/v1/tenants/00000000-0000-0000-0000-000000000000/collections"),
                            401, "session_required")
        self.assert_problem(await self.client.get("/docs"), 404, "not_found")
        request = await self.client.post("/health/ready")
        self.assert_problem(request, 405, "method_not_allowed")
        self.assertEqual(request.headers["allow"], "GET")
        openapi = (await self.client.get("/openapi.json")).json()
        paths = openapi["paths"]
        endpoints = {"/health/live", "/health/ready"}
        self.assertEqual({name for name in paths if name.startswith("/health/")}, endpoints)
        content = paths["/health/ready"]["get"]["responses"]["503"]["content"]
        self.assertEqual(set(content), {"application/problem+json"})
        contract = json.loads((ROOT / "shared" / "COMMON_API.yaml").read_text(encoding="utf-8"))
        health = openapi["components"]["schemas"]["Health"]
        for endpoint in sorted(endpoints):
            route = paths[endpoint]
            expected = contract["paths"][endpoint]["get"]
            self.assertEqual(route["get"]["operationId"], expected["operationId"])
            schema = expected["responses"]["200"]["content"]["application/json"]["schema"]
            self.assertEqual({key: health[key] for key in ("required", "additionalProperties")},
                             {key: schema[key] for key in ("required", "additionalProperties")})
            self.assertEqual(set(health["properties"]), set(schema["properties"]))
            self.assertEqual(health["properties"]["status"]["enum"], schema["properties"]["status"]["enum"])

    def assert_problem(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.headers["content-type"], "application/problem+json")
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        self.assertEqual(set(body), {"type", "title", "status", "detail", "code", "trace_id"})
        self.assertEqual(body["status"], status)
        self.assertEqual(body["code"], code)
        self.assertEqual(str(UUID(body["trace_id"])), body["trace_id"])


class NativeSettingsTests(unittest.TestCase):
    def test_runtime_probe_requires_fixed_loopback_target(self):
        identity = ":".join(("example_user", "example"))
        for target in ("localhost:5433/evidenceos_dev", "127.0.0.1:5432/evidenceos_dev",
                       "127.0.0.1:5433/other", "127.0.0.1:5433/evidenceos_dev?sslmode=require"):
            with self.subTest(target=target), self.assertRaises(ProbeError):
                database_connection(f"postgresql://{identity}@{target}")
        env = database_connection(f"postgresql://{identity}@127.0.0.1:5433/evidenceos_dev")
        self.assertEqual(env["PGOPTIONS"], "-c default_transaction_read_only=on")

    def test_database_dependent_commands_exit_nonzero_without_psql(self):
        CACHE.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="empty-path-", dir=CACHE) as path:
            env = dict(os.environ, PATH=path, NoDefaultCurrentDirectoryInExePath="1")
            for command in ("serve", "smoke"):
                with self.subTest(command=command):
                    result = subprocess.run(
                        [sys.executable, "-m", "scripts.project", command], cwd=ROOT, env=env,
                        capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"{command} failed (configured psql unavailable on PATH).", result.stderr)
