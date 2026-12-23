"""Exercise the real local generator and note transactions with synthetic sources."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
from secrets import token_bytes, token_urlsafe
from uuid import uuid4

from httpx import Client

from backend.app.index_worker import IndexWorker
from backend.app import fixtures
from backend.app.ingestion_worker import IngestionWorker
from backend.app.notes import NoteKeys
from backend.app.workspace import digest
from scripts.foundation import CACHE, live_api, timestamp
from scripts.generation_runtime import local_generation
from scripts.project import ProbeError
from scripts.retrieval_checks import expect as expect_http
from scripts.workspace_checks import TENANT_A, TENANT_B, synthetic_id, workspace_fixture


def check(condition, label):
    if not condition:
        raise ProbeError(f"E09 assertion: {label}")


def expect(response, status, code=None):
    if response.status_code != status:
        body = response.json()
        problem = body.get("code", "unexpected_response")
        detail = f" ({body['detail']})" if problem == "model_unavailable" else ""
        route = response.request.url.path.rsplit("/", 1)[-1]
        raise ProbeError(f"E09 {response.request.method} {route} expected {status}, "
                         f"got {response.status_code} {problem}{detail}")
    return expect_http(response, status, code)


def exercise(evidence):
    origin = "http://127.0.0.1:5104"
    keys = NoteKeys("v1", {"v1": token_bytes(32), "v2": token_bytes(32)})
    with workspace_fixture() as (db, store, password), ExitStack() as stack:
        generator = stack.enter_context(local_generation())
        port = stack.enter_context(live_api(store=store, origin=origin, generation=generator, note_keys=keys))
        base = f"http://127.0.0.1:{port}/api/v1"
        tenant = f"/tenants/{TENANT_A}"
        collection_id = synthetic_id("collection-a")
        collection = f"{tenant}/collections/{collection_id}"
        worker_key = token_urlsafe(32)
        db.provision_ingestion_worker(store.schema, worker_key)
        ingestion = IngestionWorker(store.schema, worker_key)

        def login(actor):
            client = stack.enter_context(Client(base_url=base, headers={"Origin": origin},
                                               timeout=155, trust_env=False))
            preauth = expect(client.get("/auth/csrf?context=login"), 200)["csrf_token"]
            expect(client.post("/auth/login", headers={"X-CSRF-Token": preauth},
                               json={"email": actor + "@example.com", "password": password}), 200)
            return client, expect(client.get("/auth/csrf"), 200)["csrf_token"]

        def headers(who, key=None):
            return {"X-CSRF-Token": who[1], "Idempotency-Key": key or str(uuid4())}

        def post(who, path, payload, key=None):
            return who[0].post(path, headers=headers(who, key), json=payload)

        def owner_sql(step, sql, **params):
            return db.execute(step, db.owner, store.schema, r'''
              SET search_path TO :"target_schema", pg_temp;
              SELECT set_config('app.tenant_id', :'tenant', false) \gset
            ''' + sql, tenant=TENANT_A, **params)

        owner, editor, viewer = (login(actor) for actor in ("owner", "editor", "viewer"))
        generator_path = collection + "/active-generator"
        expect(editor[0].put(generator_path, headers=headers(editor)), 403, "write_denied")
        expect(owner[0].put(generator_path, headers=headers(owner)), 200)
        check(expect(viewer[0].get(generator_path), 200) == {"active": True, "runtime_ready": True},
              "owner_activation")

        def upload(label, color, parent=None):
            path = collection + "/documents" if parent is None else f"{tenant}/documents/{parent['document_id']}/versions"
            fields = {"title": "Atlas relay", "version_label": label, "source_notice": "Original synthetic fixture.",
                      "rights_confirmed": "true"}
            if parent:
                fields["expected_parent_version_id"] = parent["resource_id"]
            data = f"# Cover color\nThe Atlas relay cover in {label} is painted {color}.\n"
            job = expect(editor[0].post(path, headers=headers(editor), data=fields,
                         files={"file": ("atlas.md", data.encode("utf-8"), "text/markdown")}), 202)
            check(ingestion.run_once(), "ingestion_job_claimed")
            check(expect(viewer[0].get(f"{tenant}/jobs/{job['job_id']}"), 200)["status"] == "succeeded",
                  "source_ready")
            return job

        first = upload("v1", "blue")
        second = upload("v2", "amber", first)
        v1, v2 = first["resource_id"], second["resource_id"]
        settings = expect(viewer[0].get(collection + "/indexes"), 200)
        index = expect(post(editor, collection + "/indexes", {
            "embedding_model_id": settings["embedding_model_id"], "chunker_revision": settings["chunker_revision"],
            "document_version_ids": [v1, v2],
        }), 202)
        check(IndexWorker(store.schema, worker_key).run_once(), "index_job_claimed")
        check(expect(viewer[0].get(f"{tenant}/jobs/{index['job_id']}"), 200)["status"] == "succeeded",
              "real_pinned_index_ready")
        investigation = expect(post(editor, tenant + "/investigations",
                               {"collection_id": collection_id, "title": "Relay cover review"}), 201)
        query_path = f"{tenant}/investigations/{investigation['id']}/queries"
        query = {"mode": "generation", "document_version_ids": [v2], "retriever": "bm25",
                 "index_revision_id": index["resource_id"], "question": "What color is the Atlas relay cover in v2?"}
        expect(post(editor, query_path, {**query, "document_version_ids": [synthetic_id("version-b")]}),
               404, "not_found")
        expect(post(viewer, query_path, query), 403, "write_denied")

        def generate(payload, key=None):
            receipt = expect(post(editor, query_path, payload, key), 200)
            saved = f"{tenant}/queries/{receipt['resource_id']}"
            return saved, expect(editor[0].get(saved), 200)

        saved, answer = generate(query)
        check(answer["disposition"] == "answered" and answer["tool_calls"] == [] and
              len(answer["claims"]) == 1 and "amber" in answer["claims"][0]["text"], "real_version_citation")
        quote = answer["claims"][0]
        hit, = [row for row in answer["evidence"] if row["section_id"] in quote["section_ids"]]
        source = expect(viewer[0].get(f"{tenant}/versions/{v2}/source"), 200)["data"]
        check(hit["document_version_id"] == v2 and hit["source_sha256"] == source["source_sha256"] and
              any(section["id"] == hit["section_id"] and quote["text"] in section["content"]
                  for section in source["sections"]) and
              answer["provenance"]["generator"] == generator.provenance, "exact_source_and_model_provenance")
        _, absent = generate({**query, "question": "Who approved the Atlas relay cover in v2?"})
        check(absent["disposition"] == "abstained" and absent["claims"] == [] and absent["evidence"],
              "real_abstention_with_retrieved_context")
        expect(owner[0].get(saved.replace(TENANT_A, TENANT_B)), 404, "not_found")
        evidence["verified"].extend(["exact_version_citation", "abstention_with_retrieved_context"])
        evidence.update(postgresql_server_version=db.version, generator=generator.provenance,
                        prompt_revision=answer["provenance"]["prompt_revision"])
        print("E09 real local version citation, source link and abstention passed.", flush=True)

        _, fetched = generate({**query, "tools_enabled": True,
                               "question": "Fetch the stored passage. What color is the Atlas relay cover in v2?"})
        check(fetched["disposition"] == "answered" and fetched["tool_calls"] == [
            {"ordinal": 1, "tool": "fetch_section", "decision": "allowed"},
        ], "real_fetch_tool_reads_a_selected_chunk")
        evidence["verified"].append("stored_fetch")

        tool_input = {**query, "document_version_ids": [v1, v2], "tools_enabled": True,
                      "question": "Search and compare the two Atlas relay versions, then propose a change note. "
                                  "What color is the Atlas relay cover in v2?"}
        tool_saved, result = generate(tool_input)
        check([call["tool"] for call in result["tool_calls"]] ==
              ["search_sections", "compare_versions", "propose_change_note"] and
              [call["decision"] for call in result["tool_calls"]] ==
              ["allowed", "allowed", "awaiting_confirmation"] and result["proposal_id"],
              "real_three_call_proposal_trace")
        check(owner_sql("verify synthetic comparison trace input and provenance", """
          SELECT arguments->'version_ids' = jsonb_build_array(:'v1'::text, :'v2'::text)
            AND jsonb_array_length(outcome->'chunk_ids') = 2
          FROM evidence_tool_calls WHERE query_run_id = :'query'::uuid AND tool = 'compare_versions';
        """, v1=v1, v2=v2, query=result["id"]) == ["t"], "comparison_reads_both_pinned_versions")
        check(expect(viewer[0].get(tool_saved), 200)["proposal_id"] is None, "viewer_cannot_discover_proposal")
        path = f"{tenant}/note-proposals/{result['proposal_id']}"
        proposal = expect(editor[0].get(path), 200)
        check(proposal["status"] == "pending" and "amber" in proposal["payload"]["observed_change"]
              and sha256(proposal["canonical_payload"].encode("utf-8")).hexdigest() == proposal["content_sha256"],
              "review_exact_payload")
        keys.active = "v2"
        check(expect(editor[0].get(path), 200) == proposal, "reload_preserves_token_and_expiry_after_rotation")
        for who, url in ((owner, path), (viewer, path), (owner, path.replace(TENANT_A, TENANT_B))):
            expect(who[0].get(url), 404, "not_found")
        check(owner_sql("inspect pending synthetic proposal", "SELECT count(*) FROM evidence_change_notes;") ==
              ["0"], "no_note_before_confirmation")
        evidence["verified"].extend(["three_call_pending_proposal", "chronological_scoped_comparison",
                                     "fixed_token_after_rotation"])
        print("E09 real three-call trace and editor-only pending proposal passed.", flush=True)

        confirm = path + "/confirm"
        exact = {field: proposal[field] for field in ("content_sha256", "confirmation_token")} | {"user_confirmed": True}
        expect(post(editor, confirm, {**exact, "user_confirmed": False}), 422, "invalid_input")
        expect(post(editor, confirm, {**exact, "content_sha256": "0" * 64}), 409, "confirmation_mismatch")
        expect(post(editor, confirm, {**exact, "confirmation_token": "0" * 64}), 409, "confirmation_mismatch")
        expect(post(owner, confirm, exact), 404, "not_found")
        expect(post(viewer, confirm, exact), 403, "write_denied")
        expect(editor[0].post(confirm, json=exact), 403, "csrf_failed")
        key = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as threads:
            a, b = list(threads.map(lambda _: expect(post(editor, confirm, exact, key), 201), range(2)))
        check(a == b and a["data"]["payload"] == proposal["payload"]
              and a["data"]["content_sha256"] == proposal["content_sha256"], "concurrent_exact_replay")
        expect(post(editor, confirm, exact), 409, "proposal_confirmed")
        expect(post(editor, confirm, {**exact, "content_sha256": "0" * 64}, key), 409, "idempotency_conflict")
        note = f"{tenant}/change-notes/{a['id']}"
        check(expect(viewer[0].get(note), 200) == a, "persisted_draft")
        check(owner_sql("count E09 synthetic note audit rows", """
          SELECT (SELECT count(*) FROM evidence_change_notes),
            (SELECT count(*) FROM audit_events WHERE action = 'confirm_note'),
            (SELECT count(*) FROM idempotency_records WHERE operation = 'confirm_note');
        """) == ["1|1|1"], "one_atomic_note_audit_and_receipt")

        prepare = tool_saved + "/note-proposals"
        expect(post(editor, prepare, {**proposal["payload"], "section_ids": [synthetic_id("section-b")]}),
               422, "invalid_citations")
        expiry_key = str(uuid4())
        pending = expect(post(editor, prepare, proposal["payload"], expiry_key), 201)
        check(pending == expect(post(editor, prepare, proposal["payload"], expiry_key), 201)
              and pending["signing_key_version"] == "v2", "preparation_is_idempotent")
        pending_url = f"{tenant}/note-proposals/{pending['id']}"
        pending_exact = {field: pending[field] for field in ("content_sha256", "confirmation_token")} | {
            "user_confirmed": True}
        editor_id = synthetic_id("user-editor")
        owner_sql("revoke synthetic editor membership", "UPDATE memberships SET active = false WHERE user_id = :'actor'::uuid AND tenant_id = :'tenant'::uuid;",
                  actor=editor_id)
        expect(post(editor, pending_url + "/confirm", pending_exact), 404, "not_found")
        expect(editor[0].get(pending_url), 404, "not_found")
        owner_sql("restore synthetic membership", "UPDATE memberships SET active = true WHERE user_id = :'actor'::uuid AND tenant_id = :'tenant'::uuid;",
                  actor=editor_id)
        expired = int(owner_sql("read synthetic UTC second",
                                "SELECT floor(extract(epoch FROM clock_timestamp()))::bigint - 1;")[0])
        expired_token = keys.sign(tenant=TENANT_A, actor=editor_id, proposal=pending["id"],
                                  content_hash=pending["content_sha256"], version="v2", expiry=expired)
        owner_sql("age synthetic proposal in disposable schema", """
          UPDATE evidence_note_proposals SET expires_at = to_timestamp(:'expiry'::bigint),
            created_at = to_timestamp(:'expiry'::bigint) - interval '10 minutes', token_sha256 = :'token_hash'
          WHERE id = :'id'::uuid AND tenant_id = :'tenant'::uuid;
        """, expiry=expired, id=pending["id"], token_hash=digest(expired_token))
        expect(post(editor, pending_url + "/confirm", {**pending_exact, "confirmation_token": expired_token}),
               409, "proposal_expired")
        stale = expect(post(editor, prepare, proposal["payload"]), 201)
        owner_sql("delete synthetic cited version", """
          UPDATE evidence_document_versions SET status = 'deleted'
          WHERE (tenant_id, id) = (:'tenant'::uuid, :'version'::uuid);
        """, version=v2)
        expect(viewer[0].get(note), 404, "not_found")
        expect(editor[0].get(tool_saved), 404, "not_found")
        expect(post(editor, f"{tenant}/note-proposals/{stale['id']}/confirm", {
            "content_sha256": stale["content_sha256"], "confirmation_token": stale["confirmation_token"],
            "user_confirmed": True,
        }), 404, "not_found")
        check(owner_sql("count E09 notes after rejected writes", "SELECT count(*) FROM evidence_change_notes;") ==
              ["1"], "no_additional_notes")
        evidence["verified"].extend(["one_note_audit_and_replay_receipt", "tampering", "expiration",
                                     "role_and_citation_revocation", "tenant_scope"])
    print("E09 PostgreSQL confirmation scope, token rotation, tampering, expiration and concurrent replay passed.")


def verify():
    evidence = {"task": "E09", "mode": "real_local_model_with_synthetic_sources",
                "started_at": timestamp(), "verified": [], "passed": False}
    report = CACHE / "generation-verification" / f"{uuid4().hex}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    try:
        exercise(evidence)
        evidence["passed"] = True
    except ProbeError as exc:
        evidence["failure"] = str(exc)
        raise
    finally:
        evidence["finished_at"] = timestamp()
        fixtures.write_json(report, evidence)
        print(f"Private E09 verification receipt written to {report.relative_to(CACHE.parent)}.", flush=True)
