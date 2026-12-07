"""Exercise E06 with real MiniLM, HTTP and runtime-role PostgreSQL on synthetic data."""

from base64 import b64encode
from contextlib import ExitStack
from math import isclose, isfinite, log
from secrets import token_urlsafe
from struct import pack
from uuid import uuid4

from httpx import Client

from backend.app.index_worker import IndexWorker
from backend.app.ingestion_worker import IngestionWorker
from backend.app.retrieval import CONFIG, MODEL_SHA, TOKENIZER_SHA, terms
from scripts.project import ProbeError
from scripts.research_checks import exercise_saved_research
from scripts.workspace_checks import TENANT_A, TENANT_B, synthetic_id, workspace_fixture


def check(condition, label):
    if not condition:
        raise ProbeError(f"E06 assertion: {label}")


def expect(response, status, code=None):
    check(response.status_code == status and response.headers.get("cache-control") == "no-store",
          f"expected_http_{status}_received_{response.status_code}")
    data = response.json()
    if code:
        check(response.headers.get("content-type") == "application/problem+json"
              and data.get("code") == code, f"problem_{code}")
    return data


def test_retrieval():
    from scripts.foundation import live_api

    origin = "http://127.0.0.1:5104"
    with workspace_fixture() as (db, store, password):
        with live_api(store=store, origin=origin) as port:
            exercise(db, store, password, origin, port)
    print("E06 real MiniLM, BM25 and RRF, revision isolation, lease recovery and failed promotion passed.")


def exercise(db, store, password, origin, port):
    tenant = f"/tenants/{TENANT_A}"
    collection = f"{tenant}/collections/{synthetic_id('collection-a')}"
    foreign = f"/tenants/{TENANT_B}/collections/{synthetic_id('collection-b')}"
    worker_key = token_urlsafe(32)
    db.provision_ingestion_worker(store.schema, worker_key)
    ingestion = IngestionWorker(store.schema, worker_key)
    indexing = IndexWorker(store.schema, worker_key)

    def owner_sql(step, sql, **variables):
        return db.execute(step, db.owner, store.schema, '''
          SET search_path TO :"target_schema", pg_temp;
          SELECT set_config('app.tenant_id', :'tenant', false);
        ''' + sql, tenant=TENANT_A, **variables)

    with ExitStack() as clients:
        def login(actor):
            client = clients.enter_context(Client(base_url=f"http://127.0.0.1:{port}/api/v1",
                headers={"Origin": origin}, timeout=15, trust_env=False))
            csrf = expect(client.get("/auth/csrf?context=login"), 200)["csrf_token"]
            expect(client.post("/auth/login", json={"email": actor + "@example.com", "password": password},
                               headers={"X-CSRF-Token": csrf}), 200)
            return client, expect(client.get("/auth/csrf"), 200)["csrf_token"]

        owner, editor, viewer = (login(actor) for actor in ("owner", "editor", "viewer"))

        def headers(actor, key=None):
            return {"X-CSRF-Token": actor[1], "Idempotency-Key": key or str(uuid4())}

        def poll(job, actor=viewer):
            return expect(actor[0].get(f"{tenant}/jobs/{job['job_id']}"), 200)

        def upload(text, label, parent=None):
            url = collection + "/documents" if parent is None else f"{tenant}/documents/{parent['document_id']}/versions"
            data = {"title": "Synthetic instrument", "version_label": label, "rights_confirmed": "true",
                    "source_notice": "Original synthetic text for local verification."}
            if parent:
                data["expected_parent_version_id"] = parent["resource_id"]
            job = expect(editor[0].post(url, headers=headers(editor),
                         files={"file": ("instrument.md", text.encode(), "text/markdown")}, data=data), 202)
            check(ingestion.run_once() and poll(job)["status"] == "succeeded", "upload_ready")
            return job

        first = upload("# Quartz sensor\nThe quartz sensor measures vibration.\n\n"
                       "# Cooling loop\nWater cools the experimental enclosure.", "r1")
        second = upload("# Quartz sensor\nThe quartz sensor measures temperature.\n\n"
                        "# Cooling loop\nAir cools the experimental enclosure.", "r2", first)
        v1, v2 = first["resource_id"], second["resource_id"]
        page = expect(viewer[0].get(collection + "/indexes"), 200)
        check(page["items"] == [], "no_active_revision_before_build")
        settings = {key: page[key] for key in ("embedding_model_id", "chunker_revision")}

        def rebuild(versions, actor=editor, key=None):
            return actor[0].post(collection + "/indexes", headers=headers(actor, key),
                                 json={**settings, "document_version_ids": versions})

        def promote(job, actor=owner, key=None):
            return actor[0].put(collection + "/active-index", headers=headers(actor, key),
                                json={"index_revision_id": job["resource_id"]})

        def search(versions, method="rrf", revision=None, actor=viewer, url=collection, question="quartz sensor"):
            return actor[0].post(url + "/search", json={"document_version_ids": versions, "method": method,
                                 "index_revision_id": revision, "question": question})

        expect(rebuild([v1], viewer), 403, "write_denied")
        expect(editor[0].post(collection + "/indexes", json={**settings, "document_version_ids": [v1]}),
               403, "csrf_failed")
        expect(rebuild([v1, v1]), 422, "invalid_input")
        expect(rebuild([v1, synthetic_id("version-b")]), 404, "not_found")
        expect(search([v1]), 404, "not_found")
        key = str(uuid4())
        a = expect(rebuild([v1], key=key), 202)
        check(expect(rebuild([v1], key=key), 202) == a, "queue_idempotency")
        expect(rebuild([v2], key=key), 409, "idempotency_conflict")
        check(poll(a)["status"] == "queued", "index_job_polling")
        expect(owner[0].get(f"/tenants/{TENANT_B}/jobs/{a['job_id']}"), 404, "not_found")
        claim = indexing.claim()
        check(claim and claim["job"] == a["job_id"] and poll(a)["phase"] == "embedding", "index_claim")
        owner_sql("expire synthetic E06 lease", """
          UPDATE job_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = :'job'::uuid;
        """, job=a["job_id"])
        check(indexing.finish(claim, {"error": "model_unavailable"}) is None, "stale_lease_rejected")
        check(indexing.run_once(), "reclaimed_index_job")
        done = poll(a)
        check(done["status"] == "succeeded" and done["attempt_count"] == 2
              and done["result"]["index_revision_id"] == a["resource_id"], "recovered_real_model_build")
        expect(search([v1]), 404, "not_found")
        expect(promote(a, editor), 403, "owner_required")
        key = str(uuid4())
        active = expect(promote(a, key=key), 200)
        check(expect(promote(a, key=key), 200) == active, "promotion_idempotency")

        original = {}
        for method in ("bm25", "dense", "rrf"):
            result = expect(search([v1], method), 200)
            original[method] = result
            hit = result["hits"][0]
            pinned = result["provenance"]
            check(hit["document_version_id"] == v1 and "vibration" in hit["passage"]
                  and isfinite(hit["score"]), f"{method}_ranks_real_v1_passage")
            check(pinned["index_revision_id"] == a["resource_id"]
                  and pinned["model"]["file_sha256"] == MODEL_SHA
                  and pinned["model"]["tokenizer_revision"] == TOKENIZER_SHA
                  and len(pinned["artifact_sha256"]) == 64 and len(pinned["manifest_sha256"]) == 64,
                  f"{method}_pinned_provenance")
            check(result == expect(search([v1], method), 200), f"{method}_repeatable")
        lexical, = original["bm25"]["hits"]
        dense_hits = original["dense"]["hits"]
        check(isclose(lexical["score"], 2 * log(2)), "bm25_equal_length_single_occurrences")
        check(len(dense_hits) == 2 and all(-1 <= hit["score"] <= 1 for hit in dense_hits),
              "dense_cosine_scores")
        expected_fusion = {hit["chunk_id"]: 1 / (61 + i) for i, hit in enumerate(dense_hits)}
        expected_fusion[lexical["chunk_id"]] += 1 / 61
        check(all(isclose(hit["score"], expected_fusion[hit["chunk_id"]])
                  for hit in original["rrf"]["hits"]), "rrf_adds_reciprocal_baseline_ranks")
        hit = original["rrf"]["hits"][0]
        source = expect(viewer[0].get(f"{tenant}/versions/{v1}/source"), 200)["data"]
        section = next((s for s in source["sections"] if s["id"] == hit["section_id"]), None)
        check(section is not None and section["anchor"] == hit["anchor"] and hit["passage"] in section["content"]
              and hit["source_sha256"] == source["source_sha256"], "citation_resolves_exact_source")
        check(expect(search([v1], "bm25", question="marmalade"), 200)["hits"] == [], "lexical_empty")
        expect(search([v2]), 404, "not_found")
        expect(search([v1], revision=a["resource_id"], actor=owner, url=foreign), 404, "not_found")
        expect(search([v1], actor=viewer, url=foreign), 404, "not_found")
        collections = expect(viewer[0].get(tenant + "/collections"), 200)["items"]
        other = next(item["id"] for item in collections if item["data"]["name"] == "Reference notes")
        expect(search([v1], revision=a["resource_id"], url=f"{tenant}/collections/{other}"), 404, "not_found")
        check(db.execute("check runtime index artifact privileges", db.runtime, store.schema, """
          SET search_path TO :"target_schema", pg_temp;
          SELECT has_table_privilege(current_user, 'evidence_index_chunks', 'SELECT')
              OR has_function_privilege(current_user, 'evidence_index_inputs(uuid,uuid,uuid[],text)', 'EXECUTE');
        """) == ["f"], "runtime_requires_scoped_artifact_entry_point")

        repeated = expect(rebuild([v1]), 202)
        check(indexing.run_once() and poll(repeated)["status"] == "succeeded", "repeat_build")
        for method, previous in original.items():
            result = expect(search([v1], method, revision=repeated["resource_id"]), 200)
            check(result["hits"] == previous["hits"] and
                  all(result["provenance"][key] == previous["provenance"][key]
                      for key in ("manifest_sha256", "corpus_sha256", "artifact_sha256")), f"{method}_rebuild_reproducible")

        malformed = expect(rebuild([v1, v2]), 202)
        claim = indexing.claim()
        check(claim and claim["job"] == malformed["job_id"], "incomplete_build_claim")
        check(indexing.finish(claim, {"configuration": {"format": "evidenceos-hybrid-v1"}, "chunks": []})
              == {"status": "failed"} and poll(malformed)["error_code"] == "index_incomplete", "incomplete_build_rejected")
        expect(promote(malformed), 404, "not_found")

        # Synthetic build faults exercise the private worker protocol. Successful
        # builds and all dense searches in this check use the real pinned model.
        for fault in ("configuration", "chunk_shape", "postings", "nonfinite_vector", "zero_vector"):
            rejected = expect(rebuild([v1]), 202)
            claim = indexing.claim()
            check(claim and claim["job"] == rejected["job_id"], f"{fault}_claim")
            first_component = {"nonfinite_vector": float("nan"), "zero_vector": 0.0}.get(fault, 1.0)
            vector = b64encode(pack("<f", first_component) + bytes(383 * 4)).decode("ascii")
            payload = {"configuration": dict(CONFIG), "chunks": [{
                "chunk_id": row["chunk_id"], "source_chunk_sha256": row["source_chunk_sha256"],
                "terms": terms(row["content"]), "embedding": vector,
            } for row in claim["inputs"]]}
            if fault == "configuration":
                payload["configuration"]["rrf_k"] = 61
            if fault == "chunk_shape":
                payload["chunks"] = {"unexpected": "object"}
            if fault == "postings":
                payload["chunks"][0]["terms"] = {"quartz": -1}
            check(indexing.finish(claim, payload) == {"status": "failed"}
                  and poll(rejected)["error_code"] == "index_incomplete", f"{fault}_rejected")
            expect(promote(rejected), 404, "not_found")

        damaged = expect(rebuild([v1, v2]), 202)
        check(indexing.run_once() and poll(damaged)["status"] == "succeeded", "build_promotion_candidate")
        owner_sql("damage one synthetic artifact", """
          UPDATE evidence_index_chunks SET terms = '{}'::jsonb
          WHERE index_revision_id = :'revision'::uuid AND document_version_id = :'version'::uuid;
        """, revision=damaged["resource_id"], version=v2)
        expect(search([v2], revision=damaged["resource_id"]), 404, "not_found")
        expect(promote(damaged), 409, "index_incomplete")
        check(expect(search([v1]), 200) == original["rrf"], "failed_promotion_keeps_prior_active_index")

        b = expect(rebuild([v2, v1]), 202)
        check(indexing.run_once() and poll(b)["status"] == "succeeded", "valid_replacement_build")
        candidate_hit = expect(search([v2], revision=b["resource_id"]), 200)["hits"][0]
        section_id = candidate_hit["section_id"]
        anchor_sql = "UPDATE evidence_sections SET anchor = :'anchor' WHERE id = :'section'::uuid;"
        owner_sql("change a synthetic citation anchor", anchor_sql, section=section_id, anchor="changed-anchor")
        expect(search([v2], revision=b["resource_id"]), 404, "not_found")
        expect(promote(b), 409, "index_incomplete")
        check(expect(search([v1]), 200) == original["rrf"], "citation_change_keeps_prior_active_index")
        owner_sql("restore the synthetic citation anchor", anchor_sql, section=section_id,
                  anchor=candidate_hit["anchor"])
        owner_sql("fail synthetic promotion audit insert", """
          CREATE FUNCTION e06_reject_audit() RETURNS trigger LANGUAGE plpgsql AS $$
          BEGIN RAISE check_violation; END;
          $$;
          CREATE TRIGGER e06_reject_audit BEFORE INSERT ON audit_events FOR EACH ROW
            WHEN (NEW.action = 'index.promoted') EXECUTE FUNCTION e06_reject_audit();
        """)
        retry_key = str(uuid4())
        expect(promote(b, key=retry_key), 503, "database_unavailable")
        check(expect(search([v1]), 200) == original["rrf"], "failed_commit_rolls_back_prior_active_state")
        expect(search([v2]), 404, "not_found")
        owner_sql("remove synthetic promotion audit failure", "DROP TRIGGER e06_reject_audit ON audit_events;")
        expect(promote(b, key=retry_key), 200)
        latest = expect(search([v2]), 200)
        check(latest["provenance"]["index_revision_id"] == b["resource_id"]
              and "temperature" in latest["hits"][0]["passage"]
              and all(h["document_version_id"] == v2 for h in latest["hits"]), "pre_rank_version_scope")
        both = expect(search([v1, v2]), 200)
        check({h["document_version_id"] for h in both["hits"]} == {v1, v2}, "two_requested_versions")
        check(expect(search([v1, v2]), 200) == expect(search([v2, v1]), 200), "scope_order_is_canonical")
        for method, previous in original.items():
            check(expect(search([v1], method), 200)["hits"] == previous["hits"], f"{method}_pre_rank_scope")
        check(expect(search([v1], revision=a["resource_id"]), 200) == original["rrf"], "superseded_revision_is_pinnable")
        page = expect(viewer[0].get(collection + "/indexes"), 200)
        check([item["id"] for item in page["items"] if item["data"]["state"] == "active"] == [b["resource_id"]],
              "only_one_active_revision")
        pinned = expect(viewer[0].get(collection + "/indexes", params={"revision_id": b["resource_id"], "limit": 1}), 200)
        check(len(pinned["items"]) == 1 and pinned["items"][0]["id"] == b["resource_id"]
              and set(pinned["items"][0]["data"]["document_version_ids"]) == {v1, v2}
              and pinned["next_cursor"] is None, "exact_index_lookup_returns_only_the_requested_revision")

        query_path, comparison_path, investigation_path = exercise_saved_research(
            tenant, editor, viewer, owner, headers, expect, check, v1, v2, b["resource_id"])
        query_job = f"{tenant}/jobs/{expect(viewer[0].get(query_path), 200)['job_id']}"
        compare_job = f"{tenant}/jobs/{expect(viewer[0].get(comparison_path), 200)['data']['job_id']}"
        check(db.execute("check runtime research privileges", db.runtime, store.schema, """
          SET search_path TO :"target_schema", pg_temp;
          SELECT has_table_privilege(current_user, 'evidence_feedback', 'SELECT')
            OR has_table_privilege(current_user, 'evidence_query_runs', 'INSERT')
            OR has_function_privilege(current_user, 'evidence_review_report(uuid,uuid,uuid)', 'EXECUTE');
        """) == ["f"], "research_requires_scoped_entry_points")
        owner_sql("delete synthetic version", """
          UPDATE evidence_document_versions SET status = 'deleted' WHERE id = :'version'::uuid;
        """, version=v2)
        expect(search([v2]), 404, "not_found")
        expect(search([v1, v2]), 404, "not_found")
        expect(search([v1]), 200)
        expect(viewer[0].get(query_path), 404, "not_found")
        expect(viewer[0].get(comparison_path), 404, "not_found")
        expect(viewer[0].get(query_job), 404, "not_found")
        expect(viewer[0].get(compare_job), 404, "not_found")
        history = expect(viewer[0].get(investigation_path), 200)["data"]
        check(all(item["question"] is None for item in history["queries"])
              and all(item["title"] is None for item in history["comparisons"]), "deleted_sources_redact_history")
        owner_sql("revoke synthetic viewer", """
          UPDATE memberships SET active = false WHERE (tenant_id, user_id) = (:'tenant'::uuid, md5('user-viewer')::uuid);
        """)
        expect(search([v1], revision=a["resource_id"]), 404, "not_found")
        expect(viewer[0].get(collection + "/indexes"), 404, "not_found")
        expect(viewer[0].get(investigation_path), 404, "not_found")
        print("E07 saved retrieval, comparison, feedback, replay, deleted-source and revoked-role checks passed.")
