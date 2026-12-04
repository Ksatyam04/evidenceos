"""Native PostgreSQL and HTTP regression checks for E05 using only synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from secrets import token_urlsafe
from subprocess import DEVNULL, Popen
import sys
from uuid import uuid4

from httpx import Client

from backend.app.ingestion_worker import IngestionWorker, LeaseLost
from scripts.project import ProbeError, ROOT
from scripts.workspace_checks import TENANT_A, TENANT_B, synthetic_id, workspace_fixture


def check(condition, label):
    if not condition:
        raise ProbeError(f"E05 assertion: {label}")


def expect(response, status, code=None):
    check(response.status_code == status and response.headers.get("cache-control") == "no-store",
          f"expected_http_{status}_received_{response.status_code}")
    if code:
        check(response.headers.get("content-type") == "application/problem+json"
              and response.json().get("code") == code, f"problem_{code}")
    return response.json()


def events(response):
    check(response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream"),
          "sse_content_type")
    frame = {}
    for line in response.iter_lines():
        if not line:
            if frame:
                yield frame
                frame = {}
        elif ": " in line and not line.startswith(":") and not line.startswith("retry:"):
            field, value = line.split(": ", 1)
            frame[field] = json.loads(value) if field == "data" else value


def test_ingestion():
    from scripts.foundation import live_api

    origin = "http://127.0.0.1:5104"
    with workspace_fixture() as (db, store, password):
        with live_api(store=store, origin=origin) as port:
            exercise(db, store, password, origin, port)
    print("E05 native PostgreSQL HTTP/SSE, durable recovery and tenant authorization passed.")


def exercise(db, store, password, origin, port):
    tenant = f"/tenants/{TENANT_A}"
    foreign = f"/tenants/{TENANT_B}"
    collection = f"{tenant}/collections/{synthetic_id('collection-a')}/documents"
    foreign_collection = f"{foreign}/collections/{synthetic_id('collection-b')}/documents"
    worker_key = token_urlsafe(32)
    db.provision_ingestion_worker(store.schema, worker_key)
    worker = IngestionWorker(store.schema, worker_key)
    payload = b'<h1 id="origin">Synthetic workflow</h1><p>First version</p><script>hidden_synthetic</script>'
    second = b"# Revised workflow\nSecond version\n"

    def sql(step, statement):
        return db.execute(step, db.owner, store.schema, 'SET search_path TO :"target_schema", pg_temp;\n'
                          f"SET app.tenant_id = '{TENANT_A}';\n" + statement)

    def expire_lease(job_id):
        sql("age the fixture lease and retry delay", f"""
            UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1 minute',
                available_at = clock_timestamp() - interval '30 seconds'
            WHERE id = '{job_id}';
        """)

    with ExitStack() as resources:
        def sign_in(actor):
            client = resources.enter_context(Client(base_url=f"http://127.0.0.1:{port}/api/v1",
                headers={"Origin": origin}, timeout=12, trust_env=False))
            csrf = expect(client.get("/auth/csrf?context=login"), 200)["csrf_token"]
            expect(client.post("/auth/login", json={"email": actor + "@example.com", "password": password},
                               headers={"X-CSRF-Token": csrf}), 200)
            return client, expect(client.get("/auth/csrf"), 200)["csrf_token"]

        owner, csrf = sign_in("owner")
        editor, editor_csrf = sign_in("editor")
        viewer, viewer_csrf = sign_in("viewer")
        legacy = expect(viewer.get(f"{tenant}/versions/{synthetic_id('version-a')}/source"), 200)["data"]
        check(legacy["filename"] is None and legacy["sections"][0]["content"] == "Example text",
              "baseline_ready_source_without_ingestion_row")

        def post(client=owner, target=collection, *, content=payload, label="r1", key=None, parent=None,
                 name="synthetic.html", token=csrf, rights="true"):
            data = {"title": "Synthetic upload", "version_label": label,
                    "source_notice": "Original synthetic fixture, local processing only.", "rights_confirmed": rights}
            if parent is not None:
                data["expected_parent_version_id"] = parent
            return client.post(target, files={"file": (name, content, "text/plain")}, data=data,
                               headers={"X-CSRF-Token": token, "Idempotency-Key": key or str(uuid4())})

        expect(post(token="invalid"), 403, "csrf_failed")
        expect(post(viewer, token=viewer_csrf), 403, "write_denied")
        expect(post(editor, foreign_collection, token=editor_csrf), 404, "not_found")
        expect(post(name="../private.txt"), 422, "unsafe_filename")
        expect(post(rights="false"), 422, "rights_required")
        expect(owner.post(collection, content=b"invalid multipart",
            headers={"Content-Type": "multipart/form-data; boundary=synthetic",
                     "X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}), 422, "invalid_input")
        expect(post(content=b"x" * (10 * 1024 * 1024 + 1)), 413, "upload_size")
        allowed_size = b" " * (10 * 1024 * 1024 - 1) + b"x"
        boundary = expect(post(content=allowed_size, name="limit.txt"), 202)
        check(expect(owner.post(f"{tenant}/jobs/{boundary['job_id']}/cancel",
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}), 200)["data"]["status"]
            == "cancelled", "maximum_size_upload_and_queued_cancel")

        key = str(uuid4())
        with owner.stream("GET", tenant + "/events") as response:
            stream = events(response)
            startup = next(stream)
            check(startup["event"] == "resync_required", "initial_snapshot_cursor")
            with ThreadPoolExecutor(max_workers=2) as pool:
                both = list(pool.map(lambda _: expect(post(key=key), 202), range(2)))
            first = both[0]
            check(first == both[1], "simultaneous_upload_replay")
            queued = next(stream)
            check(queued["data"]["job_id"] == first["job_id"] and queued["data"]["phase"] == "queued",
                  "live_queued")

        version, doc, job_id = first["resource_id"], first["document_id"], first["job_id"]
        job = f"{tenant}/jobs/{job_id}"
        source = f"{tenant}/versions/{version}/source"
        document = f"{tenant}/documents/{doc}"
        expect(post(key=key, label="different"), 409, "idempotency_conflict")
        expect(owner.get(source), 404, "not_found")
        expect(owner.get(f"{foreign}/jobs/{job_id}"), 404, "not_found")
        expect(owner.get(f"{foreign}/documents/{doc}"), 404, "not_found")
        expect(owner.get(f"{foreign}/versions/{version}/source"), 404, "not_found")
        expect(owner.get(f"{foreign}/collections/{synthetic_id('collection-a')}/documents"), 404, "not_found")
        expect(viewer.post(job + "/cancel", headers={"X-CSRF-Token": viewer_csrf,
               "Idempotency-Key": str(uuid4())}), 403, "write_denied")

        # Launch a distinct process that exits after committing its claim, before
        # parsing or publishing. Advance only this fixture's lease clock.
        code = ("import os, sys; from backend.app.ingestion_worker import IngestionWorker; "
                "worker = IngestionWorker(sys.argv[1], os.environ.pop('EVIDENCEOS_TEST_WORKER_KEY')); "
                "os._exit(0 if worker.claim()['job'] == sys.argv[2] else 1)")
        with Popen([sys.executable, "-c", code, store.schema, job_id], cwd=ROOT,
                   env=dict(os.environ, EVIDENCEOS_TEST_WORKER_KEY=worker_key),
                   stdout=DEVNULL, stderr=DEVNULL) as crashed:
            check(crashed.wait(timeout=15) == 0, "child_committed_claim_and_exited")
        running = expect(owner.get(job), 200)
        check(running["attempt_count"] == 1 and running["phase"] == "parsing", "durable_lease_after_exit")
        stale = sql("read fixture lease", f"SELECT lease_token FROM job_runs WHERE id = '{job_id}';")[-1]
        sql("expire fixture lease during retry delay",
            f"UPDATE job_runs SET lease_expires_at = clock_timestamp() WHERE id = '{job_id}';")
        check(worker.claim() is None, "expired_lease_respects_retry_delay")
        expire_lease(job_id)
        with owner.stream("GET", tenant + "/events", headers={"Last-Event-ID": queued["id"]}) as response:
            stream = events(response)
            check(next(stream)["data"]["phase"] == "parsing", "disconnected_phase_replayed")
            replacement = worker.claim()
            check(replacement["job"] == job_id and replacement["lease"] != stale, "new_lease_same_job")
            try:
                worker.step({**replacement, "lease": stale}, "chunking")
                check(False, "stale_worker_accepted")
            except LeaseLost:
                pass
            worker.process(replacement)
            live = [next(stream) for _ in range(4)]
            check([frame["data"]["phase"] for frame in live] == ["parsing", "chunking", "publishing", "ready"],
                  "recovery_and_live_phases")
            check([int(frame["id"]) for frame in live] == sorted({int(frame["id"]) for frame in live}),
                  "monotonic_unique_cursor")
            last = live[-1]["id"]

        scopes = sql("inspect recovered job", f"""
            SELECT outcome FROM job_attempts WHERE job_id = '{job_id}' ORDER BY attempt_no;
            SELECT count(*) FROM evidence_document_versions WHERE document_id = '{doc}';
            SELECT count(*) FROM evidence_chunks c JOIN evidence_sections s ON s.id = c.section_id
              WHERE s.document_version_id = '{version}';
        """)
        check(scopes[-4:] == ["lease_expired", "succeeded", "1", "1"], "attempt_history_and_atomic_chunks")
        original = expect(viewer.get(source), 200)["data"]
        check(original["source_sha256"] == sha256(payload).hexdigest() and
              original["sections"][0]["anchor"] == "origin" and "hidden_synthetic" not in json.dumps(original),
              "sanitized_source_and_provenance")
        check(expect(post(key=key), 202) == first, "replay_keeps_original_response_after_completion")
        db.execute("verify E05 runtime worker and byte boundaries", db.runtime, store.schema, """
          SET search_path TO :"target_schema", pg_temp;
          DO $$ BEGIN
            IF has_function_privilege(current_user, 'evidence_require_ingestion_worker(text)', 'EXECUTE')
               OR has_table_privilege(current_user, 'evidence_ingestion_worker_key', 'SELECT')
               OR has_table_privilege(current_user, 'evidence_upload_bytes', 'SELECT')
               OR has_table_privilege(current_user, 'job_runs', 'UPDATE') THEN
              RAISE EXCEPTION 'E05 assertion: runtime_grants';
            END IF;
            BEGIN
              PERFORM evidence_claim_ingestion('synthetic listener without key', repeat('0',43));
              RAISE EXCEPTION 'E05 assertion: worker_claim_requires_key';
            EXCEPTION WHEN insufficient_privilege THEN NULL;
            END;
            BEGIN
              PERFORM evidence_step_ingestion(NULL, NULL, NULL, 'ready', '{}', repeat('0',43));
              RAISE EXCEPTION 'E05 assertion: worker_transition_requires_key';
            EXCEPTION WHEN insufficient_privilege THEN NULL;
            END;
          END $$;
        """)
        sql("expire completed upload replay key", f"""
          UPDATE idempotency_records SET expires_at = clock_timestamp() - interval '1 second'
          WHERE operation = 'upload_document' AND key = '{key}';
        """)
        expect(post(key=key), 409, "idempotency_expired")

        versions = document + "/versions"
        changed = expect(post(editor, versions, name="updated.md", label="r2", parent=version,
                              content=second, token=editor_csrf), 202)
        expect(post(target=versions, name="updated.md", label="r3", parent=version), 409, "stale_parent")
        expect(post(target=versions, name="updated.md", label="r2", parent=changed["resource_id"]),
               409, "duplicate_version")
        check(worker.run_once(), "process_new_version")
        ready = expect(owner.get(document), 200)["data"]["versions"]
        check([v["status"] for v in ready] == ["ready", "ready"] and
              [v["sequence_no"] for v in ready] == [2, 1], "both_versions_persist")
        check(expect(owner.get(f"{tenant}/versions/{changed['resource_id']}/source"), 200)["data"]
              ["source_sha256"] == sha256(second).hexdigest(), "changed_source_hash")

        invalid = expect(post(target=versions, name="invalid.txt", label="bad", parent=changed["resource_id"],
                              content=b"\xff"), 202)
        check(worker.run_once(), "process_rejected_version")
        invalid_state = expect(owner.get(f"{tenant}/jobs/{invalid['job_id']}"), 200)
        check(invalid_state["status"] == "failed" and invalid_state["error_code"] == "invalid_encoding",
              "durable_parser_rejection")
        expect(owner.get(f"{tenant}/versions/{invalid['resource_id']}/source"), 404, "not_found")

        cancelled = expect(post(target=versions, label="stop", parent=invalid["resource_id"]), 202)
        running_claim = worker.claim()
        check(running_claim["job"] == cancelled["job_id"], "claim_for_running_cancel")
        worker.step(running_claim, "chunking")
        worker.step(running_claim, "publishing")
        with owner.stream("GET", tenant + "/events", headers={"Last-Event-ID": str(2**63 - 1)}) as response:
            check(next(events(response))["event"] == "resync_required", "unknown_cursor_resync")
        snapshot = expect(owner.get(document), 200)["data"]["versions"][0]
        check(snapshot["id"] == cancelled["resource_id"] and snapshot["phase"] == "publishing",
              "resync_recovers_current_phase_before_completion")
        cancel_path = f"{tenant}/jobs/{cancelled['job_id']}/cancel"
        cancel_headers = {"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}
        cancelled_state = expect(owner.post(cancel_path, headers=cancel_headers), 200)
        check(cancelled_state["data"]["status"] == "cancelled" and
              expect(owner.post(cancel_path, headers=cancel_headers), 200) == cancelled_state,
              "running_cancel_and_replay")
        try:
            worker.step(running_claim, "ready", {
                "hash": running_claim["hash"], "parser_revision": running_claim["parser_revision"],
                "chunker_revision": "synthetic", "tokenizer_revision": "synthetic",
                "sections": [["cancelled", "Synthetic heading", "Cancelled content"]],
                "chunks": [[0, "Cancelled content", 2]],
            })
            check(False, "cancelled_lease_accepted")
        except LeaseLost:
            pass
        final_ids = [invalid["resource_id"], cancelled["resource_id"]]
        for item in final_ids:
            counts = sql("verify failed artifacts absent", f"""
              SELECT count(*) FROM evidence_sections WHERE document_version_id = '{item}';
              SELECT count(*) FROM evidence_upload_bytes b JOIN evidence_document_versions v
                ON (v.tenant_id, v.stored_file_id) = (b.tenant_id, b.file_id) WHERE v.id = '{item}';
            """)
            check(counts[-2:] == ["0", "0"], "no_failed_artifact_or_raw_bytes")
        check(expect(owner.get(source), 200)["data"] == original, "earlier_version_remains_immutable")
        completed_cancel = expect(owner.post(job + "/cancel",
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}), 200)
        check(completed_cancel["data"]["status"] == "succeeded", "terminal_cancel_keeps_publication")

        # Timestamp only the named fixture event outside retention and reconnect.
        sql("expire fixture event cursor",
            f"UPDATE tenant_events SET created_at = now() - interval '8 days' WHERE id = {int(last)};")
        with owner.stream("GET", tenant + "/events", headers={"Last-Event-ID": last}) as response:
            resync = next(events(response))
            check(resync["event"] == "resync_required" and int(resync["id"]) > int(last), "expired_cursor_resync")
        check(expect(owner.get(f"{tenant}/jobs/{cancelled['job_id']}"), 200)["status"] == "cancelled",
              "snapshot_after_resync")
        with owner.stream("GET", foreign + "/events", headers={"Last-Event-ID": last}) as response:
            check(next(events(response)) == {"event": "resync_required", "id": "0", "data": {}},
                  "foreign_cursor_never_replays_foreign_payload")
        with owner.stream("GET", tenant + "/events", headers={"Last-Event-ID": "0"}) as response:
            check(next(events(response))["event"] == "resync_required", "empty_snapshot_reconnect_resyncs")

        exhausted = expect(post(name="exhausted.txt", content=b"Synthetic retry limit"), 202)
        exhausted_job = exhausted["job_id"]
        for attempt in (1, 2, 3):
            lost = worker.claim()
            check(lost["job"] == exhausted_job, "reclaim_same_job_at_attempt_limit")
            state = expect(owner.get(f"{tenant}/jobs/{exhausted_job}"), 200)
            check(state["attempt_count"] == attempt, "durable_retry_count")
            expire_lease(exhausted_job)
        check(worker.run_once(), "final_expired_lease_settled")
        dead_job = expect(owner.get(f"{tenant}/jobs/{exhausted_job}"), 200)
        check(dead_job["status"] == "dead_letter" and dead_job["error_code"] == "lease_exhausted",
              "retry_limit_dead_letters_same_job")

        pending = expect(post(editor, versions, label="revoked", parent=cancelled["resource_id"],
                              token=editor_csrf), 202)
        expect(editor.get(source), 200)
        revoked_claim = worker.claim()
        with editor.stream("GET", tenant + "/events") as response:
            stream = events(response)
            check(next(stream)["event"] == "resync_required", "authorized_stream_before_revocation")
            sql("revoke fixture editor", f"UPDATE memberships SET active = false WHERE tenant_id = '{TENANT_A}' "
                "AND user_id = md5('user-editor')::uuid;")
            check(next(stream, None) is None, "active_stream_closes_after_revocation")
        expect(editor.get(job), 404, "not_found")
        expect(editor.get(source), 404, "not_found")
        expect(editor.get(tenant + "/events"), 404, "not_found")
        try:
            worker.process(revoked_claim)
            check(False, "revoked_worker_scope_accepted")
        except LeaseLost:
            pass
        revoked = expect(owner.get(f"{tenant}/jobs/{pending['job_id']}"), 200)
        check(revoked["status"] == "failed" and revoked["error_code"] == "scope_unavailable",
              "revocation_prevents_publication")

        sql("hide a terminal fixture version", f"""
            UPDATE evidence_document_versions SET status = 'deleted' WHERE id = '{pending["resource_id"]}';
        """)
        plain_text = b"Synthetic plain text revision.\n"
        restored = expect(post(target=versions, name="plain.txt", label="plain", parent=cancelled["resource_id"],
                               content=plain_text), 202)
        check(worker.run_once(), "process_plain_text_after_hidden_version")
        plain_version = expect(owner.get(document), 200)["data"]["versions"][0]
        check(plain_version["id"] == restored["resource_id"] and plain_version["sequence_no"] == 6
              and plain_version["status"] == "ready", "hidden_version_does_not_block_append_or_reuse_sequence")
        plain_source = expect(owner.get(f"{tenant}/versions/{restored['resource_id']}/source"), 200)["data"]
        check(plain_source["sections"][0]["content"] == plain_text.decode("utf-8").strip(),
              "plain_text_source_published")

        policy_job = expect(post(name="policy.txt", content=plain_text), 202)
        sql("disable fixture collection uploads", """
            UPDATE evidence_collections SET source_policy = '{"uploads":false}'
            WHERE id = md5('collection-a')::uuid;
        """)
        expect(post(name="blocked-by-policy.txt", content=plain_text), 403, "uploads_disabled")
        check(worker.run_once(), "settle_job_after_source_policy_changed")
        policy_state = expect(owner.get(f"{tenant}/jobs/{policy_job['job_id']}"), 200)
        check(policy_state["status"] == "failed" and policy_state["error_code"] == "scope_unavailable",
              "current_source_policy_prevents_publication")
