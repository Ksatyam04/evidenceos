"""Check the database rows created by the synthetic browser journey."""

import json
from uuid import UUID, uuid4

from scripts.project import ProbeError
from scripts.workspace_checks import TENANT_A, TENANT_B, synthetic_id


def exercise_saved_research(tenant, editor, viewer, owner, headers, expect, check, old, new, revision):
    investigations = tenant + "/investigations"
    title = {"collection_id": synthetic_id("collection-a"), "title": "Version scope verification"}
    expect(viewer[0].post(investigations, headers=headers(viewer), json=title), 403, "write_denied")
    expect(editor[0].post(investigations, json=title), 403, "csrf_failed")
    created = expect(editor[0].post(investigations, headers=headers(editor), json=title), 201)
    investigation = f"{investigations}/{created['id']}"
    original = editor[0].get(investigation)
    expect(original, 200)
    edit_headers = {**headers(editor), "If-Match": original.headers["etag"]}
    edited = editor[0].patch(investigation, headers=edit_headers, json={"title": "Reviewed version scope"})
    check(expect(edited, 200)["data"]["title"] == "Reviewed version scope", "investigation_title_saved")
    expect(editor[0].patch(investigation, headers=edit_headers, json={"archived": True}), 412, "revision_mismatch")
    path = investigation + "/queries"
    body = {"question": "temperature", "mode": "retrieval", "retriever": "bm25",
            "document_version_ids": [new], "index_revision_id": revision}
    expect(editor[0].post(path, headers=headers(editor), json={**body, "mode": "generation"}),
           503, "model_unavailable")
    expect(editor[0].post(path, headers=headers(editor), json={**body, "index_revision_id": str(uuid4())}),
           409, "index_scope_unavailable")
    expect(editor[0].post(path, headers=headers(editor),
           json={**body, "document_version_ids": [synthetic_id("version-b")]}), 404, "not_found")
    key = str(uuid4())
    receipt = expect(editor[0].post(path, headers=headers(editor, key), json=body), 200)
    check(expect(viewer[0].get(f"{tenant}/jobs/{receipt['job_id']}"), 200)["status"] == "succeeded",
          "saved_query_job_visible")
    check(expect(editor[0].post(path, headers=headers(editor, key), json=body), 200) == receipt,
          "saved_query_replays_same_job_and_result")
    expect(editor[0].post(path, headers=headers(editor, key), json={**body, "question": "changed"}),
           409, "idempotency_conflict")
    query = f"{tenant}/queries/{receipt['resource_id']}"
    result = expect(viewer[0].get(query), 200)
    check(result["provenance"]["index_revision_id"] == revision and result["claims"] == []
          and all(hit["document_version_id"] == new for hit in result["evidence"])
          and "temperature" in result["evidence"][0]["passage"], "saved_exact_retrieval")
    empty = expect(editor[0].post(path, headers=headers(editor),
                   json={**body, "question": "unfindablepineapple"}), 200)
    check(expect(viewer[0].get(f"{tenant}/queries/{empty['resource_id']}"), 200)["evidence"] == [], "saved_no_matches")
    feedback = {"rating": "missing_evidence", "comment": "Private synthetic correction."}
    expect(viewer[0].post(query + "/feedback", headers=headers(viewer), json=feedback), 403, "write_denied")
    key = str(uuid4())
    submitted = expect(editor[0].post(query + "/feedback", headers=headers(editor, key), json=feedback), 201)
    check(expect(editor[0].post(query + "/feedback", headers=headers(editor, key), json=feedback), 201) == submitted,
          "feedback_replay")
    check(expect(viewer[0].get(query), 200)["my_feedback"] is None, "other_members_do_not_receive_feedback")
    comparison = {"from_version_id": old, "to_version_id": new, "mode": "retrieval"}
    compare_path = investigation + "/comparisons"
    expect(editor[0].post(compare_path, headers=headers(editor),
           json={**comparison, "to_version_id": old}), 422, "invalid_input")
    expect(editor[0].post(compare_path, headers=headers(editor),
           json={**comparison, "to_version_id": synthetic_id("version-b")}), 404, "not_found")
    key = str(uuid4())
    comparison_receipt = expect(editor[0].post(compare_path, headers=headers(editor, key), json=comparison), 200)
    check(expect(viewer[0].get(f"{tenant}/jobs/{comparison_receipt['job_id']}"), 200)["status"] == "succeeded",
          "saved_comparison_job_visible")
    check(expect(editor[0].post(compare_path, headers=headers(editor, key), json=comparison), 200)
          == comparison_receipt, "comparison_replay")
    comparison_path = f"{tenant}/comparisons/{comparison_receipt['resource_id']}"
    report = expect(viewer[0].get(comparison_path), 200)["data"]
    check(report["from_version"]["id"] == old and report["to_version"]["id"] == new
          and report["change_count"] == 2 and all(row["kind"] == "changed" for row in report["changes"]),
          "saved_comparison_with_aligned_changes")
    for path in (query, comparison_path, investigation):
        expect(owner[0].get(path.replace(TENANT_A, TENANT_B)), 404, "not_found")
    archived = editor[0].patch(investigation, headers={**headers(editor), "If-Match": edited.headers["etag"]},
                               json={"archived": True})
    check(expect(archived, 200)["data"]["archived"], "investigation_archived")
    expect(editor[0].post(compare_path, headers=headers(editor), json=comparison), 409, "investigation_archived")
    expect(editor[0].post(query + "/feedback", headers=headers(editor), json=feedback), 409, "investigation_archived")
    expect(viewer[0].get(query), 200)
    return query, comparison_path, investigation


def verify_browser_persistence(db, schema, browser_report):
    report = json.loads(browser_report.read_text(encoding="utf-8"))
    ids = report["persisted_research"]
    rows = db.execute("E07 browser persistence", db.owner, schema, """
      BEGIN READ ONLY;
      SET LOCAL search_path TO :"target_schema", pg_temp;
      SELECT set_config('app.tenant_id', :'tenant', true) \\gset
      SELECT json_build_object(
        'saved_cited_result', EXISTS (
          SELECT FROM evidence_query_runs q
          JOIN evidence_investigations i ON (i.tenant_id, i.id) = (q.tenant_id, q.investigation_id)
          JOIN evidence_retrieval_hits h ON (h.tenant_id, h.query_run_id) = (q.tenant_id, q.id)
          JOIN evidence_chunks k ON (k.tenant_id, k.id) = (h.tenant_id, h.chunk_id)
          JOIN evidence_sections s ON (s.tenant_id, s.id) = (k.tenant_id, k.section_id)
          JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (s.tenant_id, s.document_version_id)
          JOIN job_runs j ON (j.tenant_id, j.id) = (q.tenant_id, q.job_id)
          WHERE q.id = :'query'::uuid AND i.title = 'Dispatch procedure investigation'
            AND h.retriever = 'rrf' AND j.status = 'succeeded' AND s.heading = 'Verification window'
            AND v.version_label = 'v1' AND q.scope->'document_version_ids' = jsonb_build_array(v.id)
            AND q.configuration->>'index_revision_id' = q.index_revision_id::text),
        'saved_revised_cited_result', EXISTS (
          SELECT FROM evidence_query_runs q
          JOIN evidence_query_runs original ON (original.tenant_id, original.investigation_id) =
            (q.tenant_id, q.investigation_id)
          JOIN evidence_retrieval_hits h ON (h.tenant_id, h.query_run_id) = (q.tenant_id, q.id)
          JOIN evidence_chunks k ON (k.tenant_id, k.id) = (h.tenant_id, h.chunk_id)
          JOIN evidence_sections s ON (s.tenant_id, s.id) = (k.tenant_id, k.section_id)
          JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (s.tenant_id, s.document_version_id)
          JOIN job_runs j ON (j.tenant_id, j.id) = (q.tenant_id, q.job_id)
          WHERE q.id = :'revised_query'::uuid AND original.id = :'query'::uuid
            AND q.index_revision_id <> original.index_revision_id AND h.retriever = 'rrf'
            AND j.status = 'succeeded' AND s.heading = 'Verification window'
            AND v.version_label = 'v2' AND q.scope->'document_version_ids' = jsonb_build_array(v.id)
            AND q.configuration->>'index_revision_id' = q.index_revision_id::text),
        'saved_feedback', (SELECT count(*) = 1 FROM evidence_feedback
          WHERE query_run_id = :'query'::uuid AND rating = 'missing_evidence'
            AND comment = 'Synthetic feedback for the dispatch guide.'),
        'saved_comparison', EXISTS (
          SELECT FROM evidence_comparisons c
          JOIN evidence_query_runs q ON (q.tenant_id, q.investigation_id) = (c.tenant_id, c.investigation_id)
          JOIN job_runs j ON (j.tenant_id, j.id) = (c.tenant_id, c.job_id)
          JOIN evidence_document_versions v1 ON (v1.tenant_id, v1.id) = (c.tenant_id, c.from_version_id)
          JOIN evidence_document_versions v2 ON (v2.tenant_id, v2.id) = (c.tenant_id, c.to_version_id)
          WHERE c.id = :'comparison'::uuid AND q.id = :'query'::uuid AND j.status = 'succeeded'
            AND v1.version_label = 'v1' AND v2.version_label = 'v2' AND v1.document_id = v2.document_id
            AND c.report->'changes' @> '[{"kind":"changed","after":{"heading":"Verification window"}}]'::jsonb));
      COMMIT;
    """, tenant=TENANT_A, query=UUID(ids["query"]), revised_query=UUID(ids["revised_query"]),
        comparison=UUID(ids["comparison"]))
    checks = json.loads(rows[0])
    if not all(checks.values()):
        raise ProbeError("E07 browser did not persist every expected database record")
    report["postgresql_checks"] = checks
    browser_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
