-- Saved retrieval, deterministic version reviews and private feedback.
CREATE INDEX evidence_query_investigation_history
  ON evidence_query_runs (tenant_id, investigation_id, created_at DESC, id DESC);
CREATE INDEX evidence_comparison_investigation_history
  ON evidence_comparisons (tenant_id, investigation_id, job_id);

CREATE FUNCTION evidence_review_versions(tenant uuid, collection uuid, versions uuid[])
RETURNS TABLE (id uuid, document_id uuid, title text, label text, source_sha256 text, parser_revision text)
LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT v.id, d.id, d.title, v.version_label, v.source_sha256, v.parser_revision
  FROM evidence_document_versions v
  JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
  JOIN evidence_collections c ON (c.tenant_id, c.id) = (d.tenant_id, d.collection_id)
  WHERE (d.tenant_id, d.collection_id) = (tenant, collection) AND v.id = ANY(versions)
    AND v.status = 'ready' AND d.deleted_at IS NULL AND c.deleted_at IS NULL;
$$;

CREATE FUNCTION evidence_review_report(tenant uuid, old_version uuid, new_version uuid)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  WITH sections AS (
    SELECT s.*, count(*) OVER (PARTITION BY document_version_id, lower(btrim(heading))) AS heading_count,
      count(*) OVER (PARTITION BY document_version_id, anchor) AS anchor_count
    FROM evidence_sections s WHERE tenant_id = tenant AND document_version_id IN (old_version, new_version)
  ), old_sections AS (
    SELECT * FROM sections WHERE document_version_id = old_version
  ), new_sections AS (
    SELECT * FROM sections WHERE document_version_id = new_version
  ), anchors AS (
    SELECT o.id AS old_id, n.id AS new_id FROM old_sections o JOIN new_sections n USING (anchor)
    WHERE o.anchor !~ '^section-[0-9]+-*$' AND o.anchor_count = 1 AND n.anchor_count = 1
  ), old_rest AS (
    SELECT * FROM old_sections o WHERE NOT EXISTS (SELECT FROM anchors a WHERE a.old_id = o.id)
  ), new_rest AS (
    SELECT * FROM new_sections n WHERE NOT EXISTS (SELECT FROM anchors a WHERE a.new_id = n.id)
  ), pairs AS (
    SELECT * FROM anchors
    UNION ALL
    SELECT o.id, n.id FROM old_rest o FULL JOIN new_rest n ON
      lower(btrim(o.heading)) = lower(btrim(n.heading)) AND o.heading_count = 1 AND n.heading_count = 1
  ), changes AS (
    SELECT CASE WHEN o.id IS NULL THEN 'added' WHEN n.id IS NULL THEN 'removed' ELSE 'changed' END AS kind,
      o.ordinal AS old_order, n.ordinal AS new_order,
      CASE WHEN o.id IS NOT NULL THEN jsonb_build_object('section_id', o.id, 'heading', o.heading,
        'anchor', o.anchor, 'excerpt', left(o.content, 600), 'excerpt_truncated', length(o.content) > 600) END AS before,
      CASE WHEN n.id IS NOT NULL THEN jsonb_build_object('section_id', n.id, 'heading', n.heading,
        'anchor', n.anchor, 'excerpt', left(n.content, 600), 'excerpt_truncated', length(n.content) > 600) END AS after
    FROM pairs p LEFT JOIN old_sections o ON o.id = p.old_id LEFT JOIN new_sections n ON n.id = p.new_id
    WHERE (o.heading, o.content) IS DISTINCT FROM (n.heading, n.content) OR o.id IS NULL OR n.id IS NULL
  )
  SELECT jsonb_build_object('revision', 'anchor-and-unique-heading-v1', 'change_count', count(*),
    'changes', (SELECT coalesce(jsonb_agg(to_jsonb(b) - ARRAY['old_order', 'new_order']
      ORDER BY old_order NULLS LAST, new_order), '[]') FROM (
      SELECT * FROM changes ORDER BY old_order NULLS LAST, new_order LIMIT 200
    ) b)) FROM changes;
$$;

CREATE FUNCTION evidence_saved_query_visible(q evidence_query_runs)
RETURNS boolean LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT q.mode = 'retrieval' AND EXISTS (SELECT FROM evidence_index_revisions r
    JOIN stored_files f ON (f.tenant_id, f.id) = (r.tenant_id, r.artifact_file_id)
    WHERE (r.tenant_id, r.collection_id, r.id) = (q.tenant_id, q.collection_id, q.index_revision_id)
      AND r.state IN ('ready', 'active', 'superseded') AND f.status = 'available' AND f.deleted_at IS NULL)
    AND (SELECT count(*) FROM evidence_review_versions(q.tenant_id, q.collection_id,
      ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(q.scope->'document_version_ids'))))
      = jsonb_array_length(q.scope->'document_version_ids');
$$;

CREATE FUNCTION evidence_investigation_read(session_hash text, tenant uuid, resource uuid, kind text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  investigation evidence_investigations%ROWTYPE;
  q evidence_query_runs%ROWTYPE;
  comparison evidence_comparisons%ROWTYPE;
  versions uuid[];
  snapshot jsonb;
BEGIN
  PERFORM evidence_bind_tenant(session_hash, tenant);
  CASE kind
    WHEN 'investigation' THEN
      SELECT * INTO investigation FROM evidence_investigations WHERE (tenant_id, id) = (tenant, resource);
    WHEN 'query' THEN
      SELECT * INTO q FROM evidence_query_runs WHERE (tenant_id, id) = (tenant, resource);
      SELECT * INTO investigation FROM evidence_investigations WHERE (tenant_id, id) = (tenant, q.investigation_id);
    WHEN 'comparison' THEN
      SELECT * INTO comparison FROM evidence_comparisons WHERE (tenant_id, id) = (tenant, resource);
      SELECT * INTO investigation FROM evidence_investigations WHERE (tenant_id, id) = (tenant, comparison.investigation_id);
    ELSE RETURN NULL;
  END CASE;
  IF investigation.id IS NULL OR NOT EXISTS (SELECT FROM evidence_collections c
    WHERE (c.tenant_id, c.id) = (tenant, investigation.collection_id) AND c.deleted_at IS NULL) THEN RETURN NULL; END IF;

  IF kind = 'investigation' THEN
    RETURN jsonb_build_object('title', investigation.title, 'collection_id', investigation.collection_id,
      'revision', investigation.revision, 'archived', investigation.archived_at IS NOT NULL,
      'queries', (SELECT coalesce(jsonb_agg(to_jsonb(h) ORDER BY h.created_at DESC, h.id DESC), '[]') FROM (
        SELECT r.id, r.created_at, CASE WHEN evidence_saved_query_visible(r) THEN r.question END AS question
        FROM evidence_query_runs r WHERE (r.tenant_id, r.investigation_id) = (tenant, resource)
        ORDER BY r.created_at DESC, r.id DESC LIMIT 25
      ) h), 'comparisons', (SELECT coalesce(jsonb_agg(to_jsonb(h) ORDER BY h.created_at DESC, h.id DESC), '[]') FROM (
        SELECT r.id, j.created_at, (SELECT string_agg(v.title || ' / ' || v.label, ' to '
          ORDER BY v.id = r.to_version_id) FROM evidence_review_versions(tenant, investigation.collection_id,
            ARRAY[r.from_version_id, r.to_version_id]) v HAVING count(*) = 2) AS title
        FROM evidence_comparisons r JOIN job_runs j ON (j.tenant_id, j.id) = (r.tenant_id, r.job_id)
        WHERE (r.tenant_id, r.investigation_id) = (tenant, resource)
        ORDER BY j.created_at DESC, r.id DESC LIMIT 25
      ) h));
  END IF;
  IF kind = 'comparison' THEN
    versions := ARRAY[comparison.from_version_id, comparison.to_version_id];
    IF (SELECT count(*) FROM evidence_review_versions(tenant, investigation.collection_id, versions) v
        WHERE v.source_sha256 = CASE WHEN v.id = versions[1]
          THEN comparison.report->'from_version'->>'source_sha256'
          ELSE comparison.report->'to_version'->>'source_sha256' END) <> 2 THEN
      RETURN NULL;
    END IF;
    RETURN comparison.report || jsonb_build_object('investigation_id', investigation.id,
      'collection_id', investigation.collection_id, 'job_id', comparison.job_id,
      'archived', investigation.archived_at IS NOT NULL);
  END IF;

  IF evidence_saved_query_visible(q) IS DISTINCT FROM true THEN RETURN NULL; END IF;
  versions := ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(q.scope->'document_version_ids'));
  snapshot := evidence_read_index(session_hash, tenant, q.collection_id, q.index_revision_id, versions, false, false);
  IF snapshot IS NULL OR snapshot->>'manifest_sha256' IS DISTINCT FROM q.configuration->>'manifest_sha256' THEN
    RETURN NULL;
  END IF;
  RETURN jsonb_build_object('id', q.id, 'tenant_id', tenant, 'collection_id', q.collection_id,
    'investigation_id', q.investigation_id, 'archived', investigation.archived_at IS NOT NULL,
    'question', q.question, 'mode', q.mode, 'job_id', q.job_id, 'provenance', q.configuration,
    'claims', '[]'::jsonb, 'tool_calls', '[]'::jsonb, 'disposition', 'evidence_only',
    'versions', (SELECT jsonb_agg(to_jsonb(v) ORDER BY v.title, v.label, v.id)
      FROM evidence_review_versions(tenant, q.collection_id, versions) v),
    'evidence', (SELECT coalesce(jsonb_agg(jsonb_build_object('chunk_id', k.id, 'section_id', s.id,
      'document_version_id', v.id, 'document_id', v.document_id, 'title', v.title, 'label', v.label,
      'source_sha256', v.source_sha256, 'anchor', s.anchor, 'heading', s.heading,
      'passage', k.content, 'score', h.score) ORDER BY h.rank), '[]')
      FROM evidence_retrieval_hits h
      JOIN evidence_chunks k ON (k.tenant_id, k.id) = (h.tenant_id, h.chunk_id)
      JOIN evidence_sections s ON (s.tenant_id, s.id) = (k.tenant_id, k.section_id)
      JOIN evidence_review_versions(tenant, q.collection_id, versions) v ON v.id = s.document_version_id
      WHERE (h.tenant_id, h.query_run_id) = (tenant, resource)),
    'my_feedback', (SELECT jsonb_build_object('rating', f.rating) FROM evidence_feedback f
      WHERE (f.tenant_id, f.query_run_id) = (tenant, resource)
        AND f.created_by = (SELECT user_id FROM evidence_active_membership())
      ORDER BY f.created_at DESC, f.id DESC LIMIT 1));
END;
$$;

CREATE FUNCTION evidence_investigation_write(session_hash text, csrf text, tenant uuid, operation_name text,
  target uuid, idem_key text, input jsonb, ranked jsonb DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  investigation evidence_investigations%ROWTYPE;
  q evidence_query_runs%ROWTYPE;
  replay idempotency_records%ROWTYPE;
  fingerprint text;
  collection uuid;
  versions uuid[];
  snapshot jsonb;
  revision uuid;
  resource uuid;
  job uuid;
  report jsonb;
  response jsonb;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  IF idem_key IS NULL OR length(idem_key) NOT BETWEEN 8 AND 128 OR operation_name IS NULL
      OR operation_name NOT IN ('create_investigation', 'save_query', 'save_comparison', 'submit_feedback') THEN
    RETURN '{"error":"invalid_input"}';
  END IF;
  IF operation_name = 'create_investigation' THEN
    collection := target;
  ELSE
    IF operation_name = 'submit_feedback' THEN
      SELECT * INTO q FROM evidence_query_runs WHERE (tenant_id, id) = (tenant, target);
    END IF;
    SELECT * INTO investigation FROM evidence_investigations
      WHERE (tenant_id, id) = (tenant, CASE WHEN operation_name = 'submit_feedback' THEN q.investigation_id ELSE target END)
      FOR SHARE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    collection := investigation.collection_id;
  END IF;
  PERFORM FROM evidence_collections c WHERE (c.tenant_id, c.id) = (tenant, collection)
    AND c.deleted_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;

  fingerprint := encode(sha256(convert_to(jsonb_build_array(target, input)::text, 'UTF8')), 'hex');
  PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array(tenant, actor, operation_name, idem_key)::text, 0));
  SELECT * INTO replay FROM idempotency_records r
    WHERE (r.tenant_id, r.principal_id, r.operation, r.key) = (tenant, actor, operation_name, idem_key);
  IF FOUND THEN
    IF replay.request_hash <> fingerprint THEN RETURN '{"error":"idempotency_conflict"}'; END IF;
    IF replay.expires_at <= clock_timestamp() THEN RETURN '{"error":"idempotency_expired"}'; END IF;
  END IF;
  IF operation_name IN ('save_query', 'save_comparison', 'submit_feedback') THEN
    versions := CASE operation_name
      WHEN 'save_query' THEN ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(input->'document_version_ids'))
      WHEN 'save_comparison' THEN ARRAY[(input->>'from_version_id')::uuid, (input->>'to_version_id')::uuid]
      ELSE ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(q.scope->'document_version_ids')) END;
    IF cardinality(versions) NOT BETWEEN 1 AND 40 THEN RETURN '{"error":"invalid_input"}'; END IF;
    PERFORM evidence_lock_index_sources(tenant, collection, versions);
    IF (SELECT count(*) FROM evidence_review_versions(tenant, collection, versions)) <> cardinality(versions) THEN
      RETURN '{"error":"not_found"}';
    END IF;
  END IF;
  IF operation_name IN ('save_query', 'save_comparison') AND input->>'mode' IS DISTINCT FROM 'retrieval' THEN
    RETURN '{"error":"model_unavailable"}';
  END IF;
  IF operation_name = 'save_query' AND coalesce((input->>'tools_enabled')::boolean, false) THEN
    RETURN '{"error":"invalid_input"}';
  END IF;
  IF operation_name = 'submit_feedback' THEN
    IF evidence_investigation_read(session_hash, tenant, target, 'query') IS NULL THEN
      RETURN '{"error":"not_found"}';
    END IF;
  ELSIF operation_name = 'save_query' THEN
    revision := CASE WHEN replay.id IS NOT NULL THEN (SELECT index_revision_id FROM evidence_query_runs
      WHERE (tenant_id, id) = (tenant, (replay.response_body->>'resource_id')::uuid))
      ELSE coalesce((ranked->>'index_revision_id')::uuid, (input->>'index_revision_id')::uuid) END;
    snapshot := evidence_read_index(session_hash, tenant, collection, revision, versions, false, false);
    IF snapshot IS NULL THEN RETURN '{"error":"index_scope_unavailable"}'; END IF;
  END IF;
  IF replay.id IS NOT NULL THEN RETURN replay.response_body; END IF;
  IF investigation.archived_at IS NOT NULL THEN RETURN '{"error":"investigation_archived"}'; END IF;
  IF operation_name = 'save_query' AND ranked IS NULL THEN
    RETURN jsonb_build_object('collection_id', collection, 'index_revision_id', snapshot->>'index_revision_id');
  END IF;

  IF operation_name = 'create_investigation' THEN
    INSERT INTO evidence_investigations (tenant_id, collection_id, title, created_by)
      VALUES (tenant, collection, input->>'title', actor) RETURNING * INTO investigation;
    response := jsonb_build_object('id', investigation.id, 'tenant_id', tenant, 'kind', 'investigation',
      'data', jsonb_build_object('title', investigation.title, 'collection_id', collection,
      'revision', investigation.revision, 'archived', false));
  ELSIF operation_name = 'submit_feedback' THEN
    INSERT INTO evidence_feedback (tenant_id, query_run_id, created_by, rating, comment)
      VALUES (tenant, target, actor, input->>'rating', coalesce(input->>'comment', '')) RETURNING id INTO resource;
    response := jsonb_build_object('id', resource, 'tenant_id', tenant, 'kind', 'feedback',
      'data', jsonb_build_object('query_id', target, 'rating', input->>'rating'));
  ELSE
    IF operation_name = 'save_comparison' THEN
      IF (SELECT count(DISTINCT document_id) FROM evidence_review_versions(tenant, collection, versions)) <> 1 THEN
        RETURN '{"error":"different_documents"}';
      END IF;
      report := evidence_review_report(tenant, versions[1], versions[2]) || jsonb_build_object('mode', 'retrieval',
        'from_version', (SELECT to_jsonb(v) FROM evidence_review_versions(tenant, collection, versions[1:1]) v),
        'to_version', (SELECT to_jsonb(v) FROM evidence_review_versions(tenant, collection, versions[2:2]) v));
    ELSE
      IF ranked->>'manifest_sha256' IS DISTINCT FROM snapshot->>'manifest_sha256'
        OR (input->>'index_revision_id' IS NOT NULL AND revision IS DISTINCT FROM (input->>'index_revision_id')::uuid)
        OR jsonb_typeof(ranked->'hits') IS DISTINCT FROM 'array' OR jsonb_array_length(ranked->'hits') > 5
        OR EXISTS (SELECT FROM jsonb_array_elements(ranked->'hits') h WHERE NOT EXISTS (
          SELECT FROM evidence_index_chunks a WHERE (a.tenant_id, a.index_revision_id, a.chunk_id) =
            (tenant, revision, (h->>'chunk_id')::uuid) AND a.document_version_id = ANY(versions))) THEN
        RETURN '{"error":"index_scope_unavailable"}';
      END IF;
    END IF;
    INSERT INTO job_runs (tenant_id, kind, status, progress, progress_detail, requested_by)
      VALUES (tenant, operation_name, 'succeeded', 100, '{"phase":"ready"}', actor) RETURNING id INTO job;
    IF operation_name = 'save_query' THEN
      INSERT INTO evidence_query_runs (tenant_id, collection_id, investigation_id, index_revision_id, job_id,
        requested_by, question, scope, configuration, mode)
        VALUES (tenant, collection, target, revision, job, actor, input->>'question',
          jsonb_build_object('document_version_ids', versions), (snapshot - 'candidates') || jsonb_build_object(
            'method', input->>'retriever', 'limit', 5, 'prompt_revision', NULL), 'retrieval') RETURNING id INTO resource;
      INSERT INTO evidence_retrieval_hits (tenant_id, query_run_id, chunk_id, rank, score, retriever)
        SELECT tenant, resource, (h->>'chunk_id')::uuid, ord, (h->>'score')::double precision, input->>'retriever'
        FROM jsonb_array_elements(ranked->'hits') WITH ORDINALITY AS hits(h, ord);
    ELSE
      INSERT INTO evidence_comparisons (tenant_id, investigation_id, from_version_id, to_version_id, job_id, report)
        VALUES (tenant, target, versions[1], versions[2], job, report) RETURNING id INTO resource;
    END IF;
    response := jsonb_build_object('resource_id', resource, 'job_id', job, 'status', 'succeeded');
  END IF;
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
    VALUES (tenant, actor, operation_name,
      CASE operation_name WHEN 'create_investigation' THEN 'investigation' WHEN 'save_query' THEN 'query'
        WHEN 'save_comparison' THEN 'comparison' ELSE 'feedback' END,
      coalesce(resource, investigation.id), gen_random_uuid());
  INSERT INTO idempotency_records (tenant_id, principal_id, operation, key, request_hash, response_status,
    response_body, expires_at) VALUES (tenant, actor, operation_name, idem_key, fingerprint,
    CASE WHEN job IS NULL THEN 201 ELSE 200 END, response, clock_timestamp() + interval '24 hours');
  RETURN response;
END;
$$;

CREATE FUNCTION evidence_saved_research_job(session_hash text, tenant uuid, job uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  resource uuid;
  entry job_runs%ROWTYPE;
  resource_kind text;
BEGIN
  PERFORM evidence_bind_tenant(session_hash, tenant);
  SELECT * INTO entry FROM job_runs WHERE (tenant_id, id) = (tenant, job)
    AND kind IN ('save_query', 'save_comparison');
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF entry.kind = 'save_query' THEN
    SELECT id INTO resource FROM evidence_query_runs WHERE (tenant_id, job_id) = (tenant, job);
    resource_kind := 'query';
  ELSE
    SELECT id INTO resource FROM evidence_comparisons WHERE (tenant_id, job_id) = (tenant, job);
    resource_kind := 'comparison';
  END IF;
  IF evidence_investigation_read(session_hash, tenant, resource, resource_kind) IS NULL THEN RETURN NULL; END IF;
  RETURN evidence_ingestion_job(entry);
END;
$$;

CREATE FUNCTION evidence_investigation_update(session_hash text, csrf text, tenant uuid, target uuid,
  base_revision integer, changes jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  item evidence_investigations%ROWTYPE;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  SELECT i.* INTO item FROM evidence_investigations i JOIN evidence_collections c
    ON (c.tenant_id, c.id) = (i.tenant_id, i.collection_id)
    WHERE (i.tenant_id, i.id) = (tenant, target) AND c.deleted_at IS NULL FOR UPDATE OF i FOR SHARE OF c;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  IF item.revision IS DISTINCT FROM base_revision THEN RETURN '{"error":"revision_mismatch"}'; END IF;
  UPDATE evidence_investigations SET title = coalesce(changes->>'title', title), revision = revision + 1,
    archived_at = CASE (changes->>'archived')::boolean WHEN true THEN coalesce(archived_at, clock_timestamp())
      WHEN false THEN NULL ELSE archived_at END
    WHERE (tenant_id, id) = (tenant, target) RETURNING * INTO item;
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
    VALUES (tenant, actor, 'update_investigation', 'investigation', target, gen_random_uuid());
  RETURN jsonb_build_object('title', item.title, 'collection_id', item.collection_id,
    'revision', item.revision, 'archived', item.archived_at IS NOT NULL);
END;
$$;

REVOKE ALL ON FUNCTION evidence_review_versions(uuid, uuid, uuid[]), evidence_review_report(uuid, uuid, uuid),
  evidence_saved_query_visible(evidence_query_runs), evidence_investigation_read(text, uuid, uuid, text),
  evidence_investigation_write(text, text, uuid, text, uuid, text, jsonb, jsonb),
  evidence_saved_research_job(text, uuid, uuid),
  evidence_investigation_update(text, text, uuid, uuid, integer, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION evidence_investigation_read(text, uuid, uuid, text),
  evidence_investigation_write(text, text, uuid, text, uuid, text, jsonb, jsonb),
  evidence_saved_research_job(text, uuid, uuid),
  evidence_investigation_update(text, text, uuid, uuid, integer, jsonb) TO :"runtime_role";
