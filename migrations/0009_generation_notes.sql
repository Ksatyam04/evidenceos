-- Generated answers extend saved research while preserving the existing migration history.
CREATE OR REPLACE FUNCTION evidence_saved_query_visible(q evidence_query_runs)
RETURNS boolean LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT q.id IS NOT NULL AND EXISTS (SELECT FROM evidence_index_revisions r
    JOIN stored_files f ON (f.tenant_id, f.id) = (r.tenant_id, r.artifact_file_id)
    WHERE (r.tenant_id, r.collection_id, r.id) = (q.tenant_id, q.collection_id, q.index_revision_id)
      AND r.state IN ('ready', 'active', 'superseded') AND f.status = 'available' AND f.deleted_at IS NULL)
    AND (SELECT count(*) FROM evidence_review_versions(q.tenant_id, q.collection_id,
      ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(q.scope->'document_version_ids'))))
      = jsonb_array_length(q.scope->'document_version_ids');
$$;

CREATE OR REPLACE FUNCTION evidence_investigation_read(session_hash text, tenant uuid, resource uuid, kind text)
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
    'claims', coalesce((SELECT a.claims FROM evidence_answers a
      WHERE (a.tenant_id, a.query_run_id) = (tenant, resource)), '[]'::jsonb),
    'disposition', coalesce((SELECT a.disposition FROM evidence_answers a
      WHERE (a.tenant_id, a.query_run_id) = (tenant, resource)), 'evidence_only'),
    'tool_calls', (SELECT coalesce(jsonb_agg(jsonb_build_object('ordinal', t.ordinal, 'tool', t.tool,
      'decision', t.decision) ORDER BY t.ordinal), '[]') FROM evidence_tool_calls t
      WHERE (t.tenant_id, t.query_run_id) = (tenant, resource)),
    'proposal_id', (SELECT p.id FROM evidence_note_proposals p WHERE
      (p.tenant_id, p.query_run_id, p.requested_by) = (tenant, resource,
        (SELECT user_id FROM evidence_active_membership()))
      AND (SELECT role FROM evidence_active_membership()) IN ('owner', 'editor')
      ORDER BY p.created_at, p.id LIMIT 1),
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


-- Proposals can only cite sections retrieved by their query.
CREATE FUNCTION evidence_note_citations(q evidence_query_runs, payload jsonb)
RETURNS boolean LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT CASE WHEN jsonb_typeof(payload->'section_ids') = 'array' THEN
    jsonb_array_length(payload->'section_ids') BETWEEN 1 AND 40
    AND NOT EXISTS (SELECT FROM jsonb_array_elements_text(payload->'section_ids') s(id)
      WHERE NOT EXISTS (
        SELECT FROM evidence_retrieval_hits h
        JOIN evidence_chunks k ON (k.tenant_id, k.id) = (h.tenant_id, h.chunk_id)
        JOIN evidence_sections p ON (p.tenant_id, p.id) = (k.tenant_id, k.section_id)
        JOIN evidence_review_versions(q.tenant_id, q.collection_id,
          ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(q.scope->'document_version_ids'))) v
          ON v.id = p.document_version_id
        WHERE (h.tenant_id, h.query_run_id) = (q.tenant_id, q.id) AND p.id::text = s.id
      )) ELSE false END;
$$;

CREATE FUNCTION evidence_insert_note_proposal(tenant uuid, actor uuid, query uuid, envelope jsonb)
RETURNS uuid LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
  q evidence_query_runs%ROWTYPE;
  proposed uuid;
  expiry timestamptz := to_timestamp((envelope->>'expiry')::bigint);
  exact_payload text := envelope->>'canonical_payload';
BEGIN
  SELECT * INTO q FROM evidence_query_runs WHERE (tenant_id, id) = (tenant, query);
  IF expiry <= clock_timestamp() OR expiry > clock_timestamp() + interval '10 minutes'
    OR evidence_saved_query_visible(q) IS DISTINCT FROM true
    OR evidence_note_citations(q, exact_payload::jsonb) IS DISTINCT FROM true THEN RETURN NULL; END IF;
  INSERT INTO evidence_note_proposals (tenant_id, id, query_run_id, requested_by, canonical_payload,
    content_sha256, signing_key_version, token_sha256, expires_at)
    VALUES (tenant, (envelope->>'id')::uuid, query, actor, exact_payload,
      envelope->>'content_sha256', envelope->>'signing_key_version', envelope->>'token_sha256', expiry)
    RETURNING id INTO proposed;
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
    VALUES (tenant, actor, 'prepare_note', 'note_proposal', proposed, gen_random_uuid());
  RETURN proposed;
END;
$$;

CREATE FUNCTION evidence_note_read(session_hash text, tenant uuid, target uuid, kind text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  p evidence_note_proposals%ROWTYPE;
  n evidence_change_notes%ROWTYPE;
  q evidence_query_runs%ROWTYPE;
BEGIN
  PERFORM evidence_bind_tenant(session_hash, tenant);
  IF kind = 'proposal' THEN
    SELECT * INTO p FROM evidence_note_proposals WHERE (tenant_id, id) = (tenant, target)
      AND requested_by = (SELECT user_id FROM evidence_active_membership())
      AND (SELECT role FROM evidence_active_membership()) IN ('owner', 'editor');
  ELSIF kind = 'note' THEN
    SELECT * INTO n FROM evidence_change_notes WHERE (tenant_id, id) = (tenant, target);
    SELECT * INTO p FROM evidence_note_proposals WHERE (tenant_id, id) = (tenant, n.proposal_id);
  END IF;
  IF p.id IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO q FROM evidence_query_runs WHERE (tenant_id, id) = (tenant, p.query_run_id);
  IF evidence_investigation_read(session_hash, tenant, q.id, 'query') IS NULL
    OR evidence_note_citations(q, p.canonical_payload::jsonb) IS DISTINCT FROM true THEN RETURN NULL; END IF;
  IF kind = 'note' THEN
    RETURN jsonb_build_object('status', n.status, 'payload', n.canonical_payload::jsonb,
      'content_sha256', n.content_sha256, 'query_id', q.id);
  END IF;
  RETURN jsonb_build_object('id', p.id, 'tenant_id', tenant, 'actor', p.requested_by,
    'query_id', q.id, 'canonical_payload', p.canonical_payload, 'content_sha256', p.content_sha256,
    'token_sha256', p.token_sha256, 'expiry', extract(epoch FROM p.expires_at)::bigint, 'expires_at', p.expires_at,
    'signing_key_version', p.signing_key_version, 'status',
    CASE WHEN p.status = 'pending' AND p.expires_at <= clock_timestamp() THEN 'expired' ELSE p.status END);
END;
$$;

CREATE FUNCTION evidence_note_write(session_hash text, csrf text, tenant uuid, target uuid,
  idem_key text, action text, input jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  p evidence_note_proposals%ROWTYPE;
  q evidence_query_runs%ROWTYPE;
  inv evidence_investigations%ROWTYPE;
  replay idempotency_records%ROWTYPE;
  fingerprint text;
  result jsonb;
  resource uuid;
  versions uuid[];
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  IF idem_key IS NULL OR length(idem_key) NOT BETWEEN 8 AND 128
    OR action IS NULL OR action NOT IN ('prepare_note', 'confirm_note') THEN RETURN '{"error":"invalid_input"}'; END IF;
  IF action = 'confirm_note' THEN
    SELECT * INTO p FROM evidence_note_proposals WHERE (tenant_id, id, requested_by) = (tenant, target, actor)
      FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  END IF;
  SELECT * INTO q FROM evidence_query_runs WHERE (tenant_id, id) = (tenant,
    CASE WHEN action = 'confirm_note' THEN p.query_run_id ELSE target END);
  SELECT * INTO inv FROM evidence_investigations WHERE (tenant_id, id) = (tenant, q.investigation_id) FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  versions := ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(q.scope->'document_version_ids'));
  PERFORM evidence_lock_index_sources(tenant, q.collection_id, versions);
  IF evidence_investigation_read(session_hash, tenant, q.id, 'query') IS NULL THEN
    RETURN '{"error":"not_found"}';
  END IF;

  fingerprint := encode(sha256(convert_to(jsonb_build_array(target, CASE WHEN action = 'prepare_note'
    THEN input->'canonical_payload' ELSE input END)::text, 'UTF8')), 'hex');
  PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array(tenant, actor, action, idem_key)::text, 0));
  SELECT * INTO replay FROM idempotency_records r
    WHERE (r.tenant_id, r.principal_id, r.operation, r.key) = (tenant, actor, action, idem_key);
  IF FOUND AND replay.request_hash <> fingerprint THEN RETURN '{"error":"idempotency_conflict"}'; END IF;
  IF FOUND AND replay.expires_at <= clock_timestamp() THEN RETURN '{"error":"idempotency_expired"}'; END IF;
  IF action = 'confirm_note' THEN
    IF input->'user_confirmed' IS DISTINCT FROM 'true'::jsonb
      OR input->>'content_sha256' IS DISTINCT FROM p.content_sha256
      OR input->>'token_sha256' IS DISTINCT FROM p.token_sha256
      OR input->>'signing_key_version' IS DISTINCT FROM p.signing_key_version
      OR input->'expiry' IS DISTINCT FROM to_jsonb(extract(epoch FROM p.expires_at)::bigint)
      OR p.content_sha256 <> encode(sha256(convert_to(p.canonical_payload, 'UTF8')), 'hex') THEN
      RETURN '{"error":"confirmation_mismatch"}';
    END IF;
    IF evidence_note_citations(q, p.canonical_payload::jsonb) IS DISTINCT FROM true THEN
      RETURN '{"error":"not_found"}';
    END IF;
    IF replay.id IS NOT NULL THEN RETURN replay.response_body; END IF;
    IF p.status = 'confirmed' THEN RETURN '{"error":"proposal_confirmed"}'; END IF;
    IF p.status <> 'pending' OR p.expires_at <= clock_timestamp() THEN RETURN '{"error":"proposal_expired"}'; END IF;
  ELSIF replay.id IS NOT NULL THEN
    RETURN replay.response_body;
  END IF;

  IF inv.archived_at IS NOT NULL THEN RETURN '{"error":"investigation_archived"}'; END IF;
  IF action = 'prepare_note' THEN
    resource := evidence_insert_note_proposal(tenant, actor, q.id, input);
    IF resource IS NULL THEN RETURN '{"error":"invalid_citations"}'; END IF;
    result := jsonb_build_object('proposal_id', resource);
  ELSE
    INSERT INTO evidence_change_notes (tenant_id, proposal_id, confirmed_by, canonical_payload, content_sha256)
      VALUES (tenant, p.id, actor, p.canonical_payload, p.content_sha256) RETURNING id INTO resource;
    UPDATE evidence_note_proposals SET status = 'confirmed' WHERE (tenant_id, id) = (tenant, p.id);
    INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id, details)
      VALUES (tenant, actor, action, 'change_note', resource, gen_random_uuid(),
        jsonb_build_object('proposal_id', p.id, 'content_sha256', p.content_sha256));
    result := jsonb_build_object('id', resource, 'tenant_id', tenant, 'kind', 'change_note',
      'data', jsonb_build_object('status', 'draft', 'payload', p.canonical_payload::jsonb,
        'content_sha256', p.content_sha256, 'query_id', q.id));
  END IF;
  INSERT INTO idempotency_records (tenant_id, principal_id, operation, key, request_hash,
    response_status, response_body, expires_at) VALUES (tenant, actor, action, idem_key, fingerprint,
    201, result, clock_timestamp() + interval '24 hours');
  RETURN result;
END;
$$;

CREATE FUNCTION evidence_generation_pair(tenant uuid, collection uuid, versions uuid[])
RETURNS uuid[] LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT array_agg(v.id ORDER BY v.sequence_no)
  FROM evidence_review_versions(tenant, collection, versions) allowed
  JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (tenant, allowed.id)
  HAVING count(*) = 2 AND count(DISTINCT v.document_id) = 1 AND cardinality(versions) = 2;
$$;

CREATE FUNCTION evidence_generation_tool(session_hash text, tenant uuid, collection uuid,
  revision uuid, versions uuid[], manifest text, tool text, chunk uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  report jsonb;
  pair uuid[];
BEGIN
  IF tool NOT IN ('search', 'fetch', 'compare', 'propose') OR revision IS NULL OR manifest IS NULL OR
    (evidence_read_index(session_hash, tenant, collection, revision, versions, false, false)->>'manifest_sha256')
      IS DISTINCT FROM manifest OR
    NOT coalesce((SELECT role FROM evidence_active_membership()) IN ('owner', 'editor'), false)
    THEN RETURN NULL; END IF;
  IF tool IN ('search', 'propose') THEN RETURN '[]'; END IF;
  IF tool = 'compare' THEN
    pair := evidence_generation_pair(tenant, collection, versions);
    IF pair IS NULL THEN RETURN NULL; END IF;
    report := evidence_review_report(tenant, pair[1], pair[2]);
  END IF;
  RETURN (
    SELECT jsonb_agg(to_jsonb(h) - ARRAY['change_order', 'side_order', 'ordinal']
      ORDER BY h.change_order, h.side_order, h.ordinal, h.chunk_id)
    FROM (
      SELECT k.id AS chunk_id, s.id AS section_id, s.document_version_id, k.content AS passage,
        0 AS score, c.change_order, side.side_order, k.ordinal
      FROM evidence_index_chunks a
      JOIN evidence_chunks k ON (k.tenant_id, k.id) = (a.tenant_id, a.chunk_id)
      JOIN evidence_sections s ON (s.tenant_id, s.id) = (k.tenant_id, k.section_id)
      LEFT JOIN LATERAL (
        SELECT item, ord AS change_order FROM jsonb_array_elements(report->'changes')
          WITH ORDINALITY AS changes(item, ord)
        WHERE s.id::text IN (item->'before'->>'section_id', item->'after'->>'section_id')
      ) c ON tool = 'compare'
      CROSS JOIN LATERAL (SELECT CASE WHEN c.item->'before'->>'section_id' = s.id::text
        THEN 0 ELSE 1 END AS side_order) side
      WHERE (a.tenant_id, a.index_revision_id) = (tenant, revision)
        AND a.document_version_id = ANY(versions)
        AND ((tool = 'fetch' AND a.chunk_id = chunk) OR
             (tool = 'compare' AND c.change_order IS NOT NULL AND k.ordinal = 0))
      ORDER BY c.change_order, side.side_order, k.ordinal, k.id LIMIT 4
    ) h
  );
END;
$$;

CREATE FUNCTION evidence_generator_status(session_hash text, tenant uuid, collection uuid, provenance jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
BEGIN
  PERFORM evidence_bind_tenant(session_hash, tenant);
  RETURN (SELECT jsonb_build_object('active', coalesce(m.trial->'product_provenance' = provenance, false))
    FROM evidence_collections c LEFT JOIN evidence_model_artifacts m
      ON (m.tenant_id, m.id) = (c.tenant_id, c.active_generator_id)
      AND m.kind = 'generator' AND m.status = 'trial_passed'
    WHERE (c.tenant_id, c.id) = (tenant, collection) AND c.deleted_at IS NULL);
END;
$$;

CREATE FUNCTION evidence_enable_generator(session_hash text, csrf text, tenant uuid, collection uuid,
  provenance jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  model uuid;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  PERFORM evidence_bind_tenant(session_hash, tenant);
  IF (SELECT role FROM evidence_active_membership()) IS DISTINCT FROM 'owner'
    THEN RETURN '{"error":"write_denied"}'; END IF;
  SELECT active_generator_id INTO model FROM evidence_collections
    WHERE (tenant_id, id) = (tenant, collection) AND deleted_at IS NULL FOR UPDATE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  IF model IS NOT NULL AND EXISTS (SELECT FROM evidence_model_artifacts m
    WHERE (m.tenant_id, m.id) = (tenant, model) AND m.status = 'trial_passed'
      AND m.trial->'product_provenance' = provenance) THEN RETURN jsonb_build_object('id', model); END IF;
  INSERT INTO evidence_model_artifacts (tenant_id, kind, name, revision, file_sha256,
    tokenizer_revision, chat_template_revision, runtime_revision, quantization, source_url, license_notice, trial, status)
    VALUES (tenant, 'generator', provenance->>'name', provenance->>'revision', provenance->>'file_sha256',
      provenance->>'tokenizer_revision', provenance->>'chat_template_sha256', provenance->>'runtime_revision',
      provenance->>'quantization', provenance->>'source_url', provenance->>'license',
      jsonb_build_object('product_provenance', provenance), 'trial_passed') RETURNING id INTO model;
  UPDATE evidence_collections SET active_generator_id = model WHERE (tenant_id, id) = (tenant, collection);
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
    VALUES (tenant, actor, 'enable_generator', 'collection', collection, gen_random_uuid());
  RETURN jsonb_build_object('id', model);
END;
$$;

REVOKE ALL ON FUNCTION evidence_note_citations(evidence_query_runs, jsonb),
  evidence_insert_note_proposal(uuid, uuid, uuid, jsonb),
  evidence_note_read(text, uuid, uuid, text), evidence_note_write(text, text, uuid, uuid, text, text, jsonb),
  evidence_generation_pair(uuid, uuid, uuid[]),
  evidence_generation_tool(text, uuid, uuid, uuid, uuid[], text, text, uuid),
  evidence_generator_status(text, uuid, uuid, jsonb),
  evidence_enable_generator(text, text, uuid, uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION evidence_note_read(text, uuid, uuid, text),
  evidence_note_write(text, text, uuid, uuid, text, text, jsonb),
  evidence_generation_tool(text, uuid, uuid, uuid, uuid[], text, text, uuid),
  evidence_generator_status(text, uuid, uuid, jsonb),
  evidence_enable_generator(text, text, uuid, uuid, jsonb) TO :"runtime_role";

CREATE OR REPLACE FUNCTION evidence_investigation_write(session_hash text, csrf text, tenant uuid, operation_name text,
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
  generator evidence_model_artifacts%ROWTYPE;
  generation boolean := operation_name = 'save_query' AND input->>'mode' = 'generation';
  claims jsonb;
  proposal uuid;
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
  IF operation_name IN ('save_query', 'save_comparison') AND NOT generation AND input->>'mode' IS DISTINCT FROM 'retrieval' THEN
    RETURN '{"error":"model_unavailable"}';
  END IF;
  IF operation_name = 'save_query' AND NOT generation AND coalesce((input->>'tools_enabled')::boolean, false) THEN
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
  IF generation THEN
    SELECT m.* INTO generator FROM evidence_collections c
    JOIN evidence_model_artifacts m ON (m.tenant_id, m.id) = (c.tenant_id, c.active_generator_id)
    WHERE (c.tenant_id, c.id) = (tenant, collection) AND m.kind = 'generator'
      AND m.status = 'trial_passed' FOR SHARE OF m;
    IF generator.id IS NULL OR (ranked IS NOT NULL AND
      ranked->'model' IS DISTINCT FROM generator.trial->'product_provenance') THEN
      RETURN '{"error":"model_unavailable"}';
    END IF;
  END IF;
  IF operation_name = 'save_query' AND ranked IS NULL THEN
    RETURN jsonb_build_object('collection_id', collection, 'index_revision_id', snapshot->>'index_revision_id',
      'version_labels', (SELECT jsonb_object_agg(v.id, v.label) FROM evidence_review_versions(tenant, collection, versions) v),
      'comparison_pair', CASE WHEN generation THEN evidence_generation_pair(tenant, collection, versions) END,
      'generator', generator.trial->'product_provenance', 'actor', actor);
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
    IF generation AND (
        jsonb_typeof(ranked->'quotes') IS DISTINCT FROM 'array' OR jsonb_array_length(ranked->'quotes') > 3
        OR jsonb_typeof(ranked->'traces') IS DISTINCT FROM 'array' OR jsonb_array_length(ranked->'traces') > 3
        OR (ranked->>'disposition' = 'answered') IS DISTINCT FROM (jsonb_array_length(ranked->'quotes') > 0)
        OR EXISTS (SELECT FROM jsonb_array_elements(ranked->'quotes') x WHERE NOT EXISTS (
          SELECT FROM jsonb_array_elements(ranked->'hits') h JOIN evidence_chunks k
            ON (k.tenant_id, k.id) = (tenant, (h->>'chunk_id')::uuid)
          WHERE x->>'chunk_id' = h->>'chunk_id' AND length(x->>'quote') BETWEEN 1 AND 180
            AND strpos(k.content, x->>'quote') > 0
        ))
    ) THEN RETURN '{"error":"invalid_input"}'; END IF;
    INSERT INTO job_runs (tenant_id, kind, status, progress, progress_detail, requested_by)
      VALUES (tenant, operation_name, 'succeeded', 100, '{"phase":"ready"}', actor) RETURNING id INTO job;
    IF operation_name = 'save_query' THEN
      INSERT INTO evidence_query_runs (tenant_id, collection_id, investigation_id, index_revision_id, job_id,
        requested_by, question, scope, configuration, mode, generator_model_id, prompt_revision)
        VALUES (tenant, collection, target, revision, job, actor, input->>'question',
          jsonb_build_object('document_version_ids', versions), (snapshot - 'candidates') || jsonb_build_object(
            'method', input->>'retriever', 'limit', 5, 'prompt_revision', ranked->>'prompt_revision',
            'generator', ranked->'model', 'tools_enabled', coalesce((input->>'tools_enabled')::boolean, false)),
          input->>'mode', generator.id, ranked->>'prompt_revision') RETURNING id INTO resource;
      INSERT INTO evidence_retrieval_hits (tenant_id, query_run_id, chunk_id, rank, score, retriever)
        SELECT tenant, resource, (h->>'chunk_id')::uuid, ord, (h->>'score')::double precision, input->>'retriever'
        FROM jsonb_array_elements(ranked->'hits') WITH ORDINALITY AS hits(h, ord);
      IF generation THEN
        SELECT coalesce(jsonb_agg(jsonb_build_object('text', x->>'quote',
          'section_ids', jsonb_build_array(k.section_id)) ORDER BY ord), '[]') INTO claims
        FROM jsonb_array_elements(ranked->'quotes') WITH ORDINALITY AS quotes(x, ord)
        JOIN evidence_chunks k ON (k.tenant_id, k.id) = (tenant, (x->>'chunk_id')::uuid);
        INSERT INTO evidence_answers (tenant_id, query_run_id, disposition, claims, validation, metrics)
          VALUES (tenant, resource, ranked->>'disposition', claims,
            '{"method":"exact-substring-in-pinned-chunk"}', ranked->'metrics');
        IF ranked->'proposal' IS NOT NULL AND ranked->'proposal' <> 'null'::jsonb THEN
          proposal := evidence_insert_note_proposal(tenant, actor, resource, ranked->'proposal');
          IF proposal IS NULL THEN RAISE EXCEPTION 'Invalid generated proposal'; END IF;
        END IF;
        INSERT INTO evidence_tool_calls (tenant_id, query_run_id, ordinal, tool, arguments, decision, outcome)
          SELECT tenant, resource, ord, t->>'tool', t->'arguments', t->>'decision',
            CASE WHEN t->>'decision' = 'awaiting_confirmation' AND proposal IS NOT NULL
              THEN jsonb_build_object('proposal_id', proposal) ELSE t->'outcome' END
          FROM jsonb_array_elements(ranked->'traces') WITH ORDINALITY AS traces(t, ord);
      END IF;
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

