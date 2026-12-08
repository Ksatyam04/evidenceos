"""E10 smoke assertions against native PostgreSQL and a disposable API."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from secrets import token_urlsafe
from uuid import uuid4

from httpx import Client

from backend.app.ingestion_worker import IngestionWorker
from scripts.evaluation_candidates import FIXTURE, draft_payload
from scripts.project import ProbeError
from scripts.workspace_checks import TENANT_A, TENANT_B, synthetic_id, workspace_fixture


def check(condition, label):
    if not condition:
        raise ProbeError(f"E10 assertion: {label}")


def expect(response, status, code=None):
    check(response.status_code == status and response.headers.get("cache-control") == "no-store",
          f"HTTP {response.request.method} expected {status} received {response.status_code}")
    data = response.json()
    if code:
        check(response.headers.get("content-type") == "application/problem+json" and data["code"] == code,
              f"problem {code}")
    return data


def test_evaluation_registry():
    from scripts.foundation import live_api

    origin = "http://127.0.0.1:5104"
    with workspace_fixture() as (db, store, password), live_api(store=store, origin=origin) as port, ExitStack() as clients:
        def sign_in(actor):
            client = clients.enter_context(Client(base_url=f"http://127.0.0.1:{port}/api/v1",
                headers={"Origin": origin}, timeout=12, trust_env=False))
            csrf = expect(client.get("/auth/csrf?context=login"), 200)["csrf_token"]
            expect(client.post("/auth/login", json={"email": actor + "@example.com", "password": password},
                               headers={"X-CSRF-Token": csrf}), 200)
            return client, expect(client.get("/auth/csrf"), 200)["csrf_token"]

        owner, owner_csrf = sign_in("owner")
        editor, editor_csrf = sign_in("editor")
        viewer, viewer_csrf = sign_in("viewer")
        tenant = f"/tenants/{TENANT_A}"
        root = f"{tenant}/evaluation-suites"
        foreign = f"/tenants/{TENANT_B}/evaluation-suites"
        collection = synthetic_id("collection-a")
        worker_key = token_urlsafe(32)
        db.provision_ingestion_worker(store.schema, worker_key)
        worker = IngestionWorker(store.schema, worker_key)

        def post(client, csrf, path, body, key=None):
            return client.post(path, json=body, headers={"Idempotency-Key": key or str(uuid4()), "X-CSRF-Token": csrf})

        sql_prefix = 'SET search_path TO :"target_schema", pg_temp;\n'
        legacy_suite = db.execute("seed synthetic pre-registry draft", db.owner, store.schema, sql_prefix + r"""
            SELECT set_config('app.tenant_id', :'tenant', false) \gset
            INSERT INTO evidence_evaluation_items (tenant_id, suite_id, family_id, split, question, labels)
              SELECT tenant_id, id, 'legacy', 'development', 'Legacy candidate with an invalid version?',
                '{"document_version_ids":["invalid"]}'::jsonb
              FROM evidence_evaluation_suites WHERE name = 'Synthetic suite metadata'
              RETURNING suite_id;
        """, tenant=TENANT_A)[0]
        legacy_path = f"{root}/{legacy_suite}"
        legacy = expect(owner.get(legacy_path), 200)["data"]
        check(legacy["items"] == [] and legacy["counts"]["approved"] == 0
              and legacy["draft_manifest_sha256"], "legacy labels fail closed without breaking registry reads")
        expect(post(owner, owner_csrf, f"{legacy_path}/freeze",
                    {"manifest_sha256": legacy["draft_manifest_sha256"],
                     "disclosure": {"status": "none_declared", "notes": ""}}), 422, "invalid_input")

        parent = None
        sources = []
        for label in ("v1", "v2"):
            name = f"station-{label}.md"
            fields = {"title": "Rivermark station manual", "version_label": label, "rights_confirmed": "true",
                      "source_notice": "Original synthetic evaluation fixture"}
            if parent:
                fields["expected_parent_version_id"] = parent
            upload_path = f"{tenant}/collections/{collection}/documents" if not parent else f"{tenant}/documents/{document}/versions"
            receipt = expect(editor.post(upload_path, data=fields,
                files={"file": (name, (FIXTURE / name).read_bytes(), "text/markdown")},
                headers={"X-CSRF-Token": editor_csrf, "Idempotency-Key": str(uuid4())}), 202)
            check(worker.run_once(), "synthetic manual processed by parser")
            parent, document = receipt["resource_id"], receipt["document_id"]
            sources.append(expect(editor.get(f"{tenant}/versions/{parent}/source"), 200))

        payload = draft_payload(collection, sources)
        allocation = Counter(item["split"] for item in payload["items"])
        check(allocation == {"development": 40, "final": 20}, "unreviewed 40/20 source-bound candidates")
        check(len({item["question"] for item in payload["items"]}) == 60
              and all(any(item["split"] == split and len(item["labels"]["document_version_ids"]) == 2
                          for item in payload["items"]) for split in allocation)
              and all(any(item["split"] == split and not item["labels"]["answerable"]
                          for item in payload["items"]) for split in allocation),
              "unique candidates with version comparisons and abstention in both splits")
        expect(post(viewer, viewer_csrf, root, payload), 403, "write_denied")
        expect(post(editor, "invalid", root, payload), 403, "csrf_failed")
        expect(post(editor, editor_csrf, foreign, payload), 404, "not_found")
        sample = payload["items"][0]
        expect(post(editor, editor_csrf, root, {**payload, "items": [{**sample, "reviewed": True}]}),
               422, "invalid_input")
        out_of_scope = {**sample, "labels": {**sample["labels"], "document_version_ids": [synthetic_id("version-b")]}}
        expect(post(editor, editor_csrf, root, {**payload, "items": [out_of_scope]}), 422, "source_scope_unavailable")
        wrong_version = {**sample, "labels": {**sample["labels"], "document_version_ids": [sources[0]["id"]]}}
        expect(post(editor, editor_csrf, root, {**payload, "items": [wrong_version]}), 422, "source_scope_unavailable")
        register_key = str(uuid4())
        registered = expect(post(editor, editor_csrf, root, payload, register_key), 201)
        check(expect(post(editor, editor_csrf, root, payload, register_key), 201) == registered, "draft replay")
        expect(post(editor, editor_csrf, root, {**payload, "name": "Changed"}, register_key), 409, "idempotency_conflict")
        path = f"{root}/{registered['id']}"
        expect(owner.get(f"{foreign}/{registered['id']}"), 404, "not_found")
        check(any(item["id"] == registered["id"] for item in expect(viewer.get(root), 200)["items"]), "registry listing")
        check(expect(viewer.get(path), 200)["data"]["items"] == [], "viewer receives draft metadata only")

        def get_suite(client=owner):
            return expect(client.get(path), 200)["data"]

        draft = get_suite()
        check(draft["counts"] == {"development": 40, "final": 20, "historical": 0, "adversarial": 0,
                                  "approved": 0, "total": 60}, "draft has zero approvals")
        first_manifest = draft["draft_manifest_sha256"]
        freeze_path = f"{path}/freeze"
        def freeze_body(manifest):
            return {"manifest_sha256": manifest, "disclosure": {"status": "known", "notes": "Synthetic fixture."}}

        expect(post(viewer, viewer_csrf, freeze_path, freeze_body(first_manifest)), 403, "write_denied")
        expect(post(editor, editor_csrf, freeze_path, freeze_body(first_manifest)), 403, "owner_required")
        expect(post(owner, owner_csrf, freeze_path, freeze_body(first_manifest)), 409, "reviews_required")
        item = next(value for value in draft["items"] if value["question"] == sample["question"])
        item_path = f"{path}/items/{item['id']}"

        def review(value, decision="approve", key=None, alias=None):
            body = {"item_sha256": value["item_sha256"], "decision": decision, "human_review_confirmed": True}
            if alias:
                body["canonical_item_id"] = alias
            return post(editor, editor_csrf, f"{path}/items/{value['id']}/reviews", body, key)

        expect(post(editor, editor_csrf, f"{item_path}/reviews",
            {"item_sha256": item["item_sha256"], "decision": "approve"}), 422, "invalid_input")
        expect(post(viewer, viewer_csrf, f"{item_path}/reviews",
            {"item_sha256": item["item_sha256"], "decision": "approve", "human_review_confirmed": True}),
            403, "write_denied")
        reject_key = str(uuid4())
        rejection = expect(review(item, "reject", reject_key), 200)
        check(expect(review(item, "reject", reject_key), 200) == rejection, "review replay")
        expect(review(item, key=reject_key), 409, "idempotency_conflict")
        check(get_suite()["counts"]["approved"] == 0, "rejection leaves zero approved")
        expect(review(item), 200)
        expect(editor.patch(item_path, json=sample, headers={"X-CSRF-Token": editor_csrf}), 428, "revision_required")
        revised = expect(editor.patch(item_path, json=sample,
            headers={"X-CSRF-Token": editor_csrf, "If-Match": f'"{item["item_sha256"]}"'}), 200)["data"]
        check(revised["revision"] == 2 and get_suite()["counts"]["approved"] == 0, "revision clears approval")
        expect(review(item), 412, "item_changed")
        expect(review(item, "reject", reject_key), 412, "item_changed")
        expect(post(owner, owner_csrf, freeze_path, freeze_body(first_manifest)), 409, "manifest_changed")

        # All approvals below are test-only attestations in the disposable
        # schema. These test calls never record actual gold review.
        def approve(value):
            return expect(review(value), 200)["data"]["reviewer_id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            reviewers = list(pool.map(approve, get_suite(editor)["items"]))
        check(set(reviewers) == {synthetic_id("user-editor")}, "authenticated synthetic reviewer provenance")
        reviewed = get_suite()
        check(reviewed["counts"]["approved"] == 60, "all fixture revisions approved")
        approved_original = next(value for value in reviewed["items"] if value["id"] == item["id"])
        related = next(value for value in reviewed["items"]
                       if value["family_id"] == item["family_id"] and value["id"] != item["id"])
        expect(review(related, alias=approved_original["id"]), 200)

        final_item = next(value for value in reviewed["items"] if value["split"] == "final")
        final_path = f"{path}/items/{final_item['id']}"
        final_payload = next(value for value in payload["items"] if value["question"] == final_item["question"])

        def revise_final(value, before):
            return expect(editor.patch(final_path, json=value, headers={"X-CSRF-Token": editor_csrf,
                "If-Match": f'"{before["item_sha256"]}"'}), 200)["data"]

        conflict = revise_final({**final_payload, "family_id": sample["family_id"]}, final_item)
        expect(review(conflict), 409, "canonical_family_conflict")
        # Link an unrelated revision to the wrong split to exercise the
        # partition guard without creating a bypass for previously known keys.
        conflict = revise_final({**final_payload, "split": "development"}, conflict)
        expect(review(conflict), 200)
        expect(post(owner, owner_csrf, freeze_path, freeze_body(get_suite()["draft_manifest_sha256"])),
               409, "invalid_split")
        other = next(value for value in reviewed["items"] if value["split"] == "development")
        original = next(value for value in payload["items"] if value["question"] == other["question"])

        def move_development(value, before):
            return expect(editor.patch(f"{path}/items/{other['id']}", json=value, headers={
                "X-CSRF-Token": editor_csrf, "If-Match": f'"{before["item_sha256"]}"'}), 200)["data"]

        moved = move_development({**original, "split": "final"}, other)
        expect(review(moved), 200)
        expect(post(owner, owner_csrf, freeze_path, freeze_body(get_suite()["draft_manifest_sha256"])),
               409, "family_split_conflict")
        expect(review(move_development(original, moved)), 200)
        restored = revise_final(final_payload, conflict)
        final_review_key = str(uuid4())
        expect(review(restored, key=final_review_key), 200)
        ready = get_suite()
        digest = ready["draft_manifest_sha256"]
        freeze_input = freeze_body(digest)
        expect(post(owner, owner_csrf, freeze_path, {"manifest_sha256": digest}), 422, "invalid_input")
        expect(post(owner, owner_csrf, freeze_path, {**freeze_input, "disclosure": {"status": "known", "notes": ""}}),
               422, "invalid_input")
        freeze_key = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as pool:
            frozen = list(pool.map(lambda _: expect(post(owner, owner_csrf, freeze_path, freeze_input, freeze_key), 200),
                                   range(2)))
        check(frozen[0] == frozen[1] and frozen[0]["data"]["manifest_sha256"] == digest, "atomic freeze and replay")
        expect(post(owner, owner_csrf, freeze_path, freeze_input), 409, "suite_frozen")
        expect(review(restored, key=final_review_key), 409, "suite_frozen")
        expect(editor.patch(final_path, json=final_payload, headers={"X-CSRF-Token": editor_csrf,
            "If-Match": f'"{restored["item_sha256"]}"'}), 409, "suite_frozen")
        for client in (owner, editor, viewer):
            sealed = get_suite(client)
            check(sealed["manifest_sha256"] == digest and sealed["final_unsealed_at"] is None
                  and len(sealed["items"]) == 40 and all(row["split"] == "development" for row in sealed["items"])
                  and final_item["question"] not in str(sealed), "final items sealed for all roles")
        expect(post(owner, owner_csrf, f"{path}/runs", {}), 404, "not_found")

        paraphrase = {**sample, "question": "At what UTC time does Rivermark accept queue batches?",
                      "family_id": "queue-alias"}
        clone = expect(post(editor, editor_csrf, root,
            {**payload, "name": "Synthetic clone", "items": [sample, paraphrase]}), 201)
        clone_path = f"{root}/{clone['id']}"
        clone_items = {row["question"]: row for row in expect(editor.get(clone_path), 200)["data"]["items"]}
        original_item = clone_items[sample["question"]]
        alias = clone_items[paraphrase["question"]]

        def approve_clone(value, related=None):
            body = {"item_sha256": value["item_sha256"], "decision": "approve", "human_review_confirmed": True}
            if related:
                body["canonical_item_id"] = related
            return expect(post(editor, editor_csrf, f"{clone_path}/items/{value['id']}/reviews", body), 200)["data"]

        original_review = approve_clone(original_item)
        approve_clone(alias, original_item["id"])
        expect(editor.patch(f"{clone_path}/items/{original_item['id']}", json=sample, headers={
            "X-CSRF-Token": editor_csrf, "If-Match": f'"{original_item["item_sha256"]}"',
        }), 200)

        # Exercise the runtime login independently of HTTP. The migration role
        # reads only boolean assertions from the disposable schema.
        grants = db.execute("check runtime registry grants", db.runtime, store.schema, sql_prefix + """
            SELECT NOT has_column_privilege(current_user, 'evidence_evaluation_items', 'labels', 'SELECT')
              AND NOT has_table_privilege(current_user, 'evidence_evaluation_reviews', 'SELECT')
              AND NOT has_table_privilege(current_user, 'evidence_evaluation_family_keys', 'SELECT')
              AND NOT has_table_privilege(current_user, 'evidence_evaluation_suites', 'UPDATE')
              AND NOT has_function_privilege(current_user, 'evidence_eval_manifest(evidence_evaluation_suites)', 'EXECUTE');
        """)
        check(grants == ["t"], "runtime cannot bypass review or read labels directly")
        checks = db.execute("inspect frozen synthetic registry records", db.owner, store.schema, sql_prefix + r"""
            SELECT set_config('app.tenant_id', :'tenant', false) \gset
            SELECT manifest_sha256 = evidence_eval_hash(freeze_manifest)
              AND jsonb_array_length(freeze_manifest->'items') = 60
              AND freeze_disclosure->'declaration'->>'status' = 'known'
              AND frozen_by = md5('user-owner')::uuid
              AND 1 = (SELECT count(*) FROM audit_events WHERE action = 'evaluation_freeze')
              AND 0 = (SELECT count(*) FROM evidence_evaluation_runs)
              AND 0 = (SELECT count(*) FROM evidence_evaluation_exposures)
              AND EXISTS (SELECT FROM evidence_evaluation_reviews r JOIN evidence_evaluation_items i
                ON (r.tenant_id, r.suite_id, r.item_id) = (i.tenant_id, i.suite_id, i.id)
                WHERE r.id = :'rejection'::uuid AND r.decision = 'reject'
                  AND r.item_snapshot->>4 = '1' AND i.revision > 1
                  AND r.item_sha256 = evidence_eval_hash(r.item_snapshot))
              AND NOT EXISTS (SELECT FROM jsonb_array_elements(freeze_manifest->'items') m
                WHERE jsonb_array_length(m->'sources') < 1 OR m->'review'->>'decision' <> 'approve')
              AND EXISTS (SELECT FROM jsonb_array_elements(freeze_manifest->'items') m
                JOIN evidence_evaluation_reviews r ON r.tenant_id = :'tenant'::uuid
                  AND r.id = (m->'review'->>'alias_review_event_id')::uuid
                WHERE m->>'id' = :'related' AND r.item_id = :'original'::uuid AND r.decision = 'approve')
              AND EXISTS (SELECT FROM evidence_evaluation_reviews a JOIN evidence_evaluation_reviews r
                ON (r.tenant_id, r.item_id, r.id) = (a.tenant_id, a.alias_item_id, a.alias_review_event_id)
                JOIN evidence_evaluation_items i ON (i.tenant_id, i.id) = (r.tenant_id, r.item_id)
                WHERE a.item_id = :'alias'::uuid AND r.id = :'original_review'::uuid
                  AND a.canonical_group_sha256 = r.canonical_group_sha256
                  AND i.review_event_id IS NULL AND i.revision = 2)
            FROM evidence_evaluation_suites WHERE id = :'suite'::uuid;
        """, tenant=TENANT_A, suite=registered["id"], alias=alias["id"], rejection=rejection["data"]["review_id"],
            original_review=original_review["review_id"], related=related["id"], original=item["id"])
        check(checks == ["t"], "manifest digest, source pins, audit uniqueness and no unseal")

        db.execute("revoke synthetic editor and source version", db.owner, store.schema, sql_prefix + r"""
            SELECT set_config('app.tenant_id', :'tenant', false) \gset
            UPDATE memberships SET active = false WHERE tenant_id = :'tenant'::uuid AND user_id = md5('user-editor')::uuid;
            UPDATE evidence_document_versions SET status = 'deleted' WHERE id = :'version'::uuid;
        """, tenant=TENANT_A, version=sources[1]["id"])
        expect(editor.get(path), 404, "not_found")
        expect(review(restored), 404, "not_found")
        after_delete = get_suite()
        check(len(after_delete["items"]) < 40 and all(sources[1]["id"] not in row["labels"]["document_version_ids"]
                    for row in after_delete["items"]), "deleted source hides dependent labels")
    print("E10 passed: 60 unreviewed source-bound candidates, authenticated fixture reviews, frozen manifest, sealed final labels and tenant isolation.")
