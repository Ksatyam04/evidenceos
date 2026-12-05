-- Versioned private retrieval artifacts. Only scoped security-definer entry points
-- can read their payload; no runtime table grants are added.
CREATE TABLE evidence_index_chunks (
  tenant_id uuid NOT NULL,
  index_revision_id uuid NOT NULL,
  document_version_id uuid NOT NULL,
  chunk_id uuid NOT NULL,
  source_chunk_sha256 text NOT NULL CHECK (source_chunk_sha256 ~ '^[0-9a-f]{64}$'),
  terms jsonb NOT NULL CHECK (jsonb_typeof(terms) = 'object'),
  embedding bytea NOT NULL CHECK (octet_length(embedding) = 1536),
  PRIMARY KEY (tenant_id, index_revision_id, chunk_id),
  FOREIGN KEY (tenant_id, index_revision_id, document_version_id)
    REFERENCES evidence_index_members (tenant_id, index_revision_id, document_version_id),
  FOREIGN KEY (tenant_id, chunk_id) REFERENCES evidence_chunks (tenant_id, id)
);
CREATE INDEX evidence_index_chunk_scope
  ON evidence_index_chunks (tenant_id, index_revision_id, document_version_id);
ALTER TABLE evidence_index_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence_index_chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON evidence_index_chunks USING (
  tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
);
REVOKE ALL ON evidence_index_chunks FROM PUBLIC, :"runtime_role";

CREATE FUNCTION evidence_minilm_id(tenant uuid)
RETURNS uuid LANGUAGE sql IMMUTABLE SET search_path FROM CURRENT AS $$
  SELECT md5(tenant::text || ':evidenceos:minilm:1110a24:onnx-1.23.2')::uuid
$$;

CREATE FUNCTION evidence_index_inputs(tenant uuid, collection uuid, versions uuid[], chunker text)
RETURNS TABLE (version_id uuid, source_sha256 text, parser_revision text, section_id uuid,
  anchor text, chunk_id uuid, content text, source_chunk_sha256 text, chunk_tokenizer text)
LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT v.id, v.source_sha256, v.parser_revision, s.id, s.anchor, ch.id, ch.content,
         encode(sha256(convert_to(jsonb_build_array(s.id, s.ordinal, s.anchor, ch.ordinal,
           ch.tokenizer_revision, ch.content)::text, 'UTF8')), 'hex'), ch.tokenizer_revision
  FROM evidence_collections c
  JOIN evidence_documents d ON (d.tenant_id, d.collection_id) = (c.tenant_id, c.id)
  JOIN evidence_document_versions v ON (v.tenant_id, v.document_id) = (d.tenant_id, d.id)
  JOIN evidence_sections s ON (s.tenant_id, s.document_version_id) = (v.tenant_id, v.id)
  JOIN evidence_chunks ch ON (ch.tenant_id, ch.section_id) = (s.tenant_id, s.id)
  WHERE (c.tenant_id, c.id) = (tenant, collection)
    AND d.deleted_at IS NULL AND c.deleted_at IS NULL AND v.status = 'ready'
    AND s.source_sha256 = v.source_sha256 AND v.id = ANY(versions)
    AND ch.chunker_revision = chunker
$$;

CREATE FUNCTION evidence_lock_index_sources(tenant uuid, collection uuid, versions uuid[])
RETURNS void LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  PERFORM d.id FROM evidence_documents d JOIN evidence_document_versions v
    ON (v.tenant_id, v.document_id) = (d.tenant_id, d.id)
  WHERE (d.tenant_id, d.collection_id) = (tenant, collection) AND v.id = ANY(versions)
  ORDER BY d.id, v.id FOR SHARE OF d, v;
END;
$$;

CREATE FUNCTION evidence_index_source_manifest(tenant uuid, collection uuid, versions uuid[], chunker text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT jsonb_agg(to_jsonb(source) ORDER BY source.version_id) FROM (
    SELECT DISTINCT i.version_id, i.source_sha256, i.parser_revision, i.chunk_tokenizer
    FROM evidence_index_inputs(tenant, collection, versions, chunker) i
  ) source
$$;

CREATE FUNCTION evidence_index_artifact_hash(tenant uuid, revision uuid, versions uuid[])
RETURNS text LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT encode(sha256(convert_to(jsonb_agg(
    jsonb_build_array(a.document_version_id, a.chunk_id, a.source_chunk_sha256, a.terms,
      encode(sha256(a.embedding), 'hex')) ORDER BY a.chunk_id)::text, 'UTF8')), 'hex')
  FROM evidence_index_chunks a WHERE (a.tenant_id, a.index_revision_id) = (tenant, revision)
    AND (versions IS NULL OR a.document_version_id = ANY(versions))
$$;

CREATE FUNCTION evidence_index_model(tenant uuid, model uuid)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT to_jsonb(m) - 'tenant_id' - 'trial' - 'created_at'
  FROM evidence_model_artifacts m WHERE (m.tenant_id, m.id) = (tenant, model)
    AND m.kind = 'embedding' AND m.status = 'registered'
    AND m.revision = '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
    AND m.file_sha256 = '6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452'
    AND m.tokenizer_revision = 'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037'
    AND m.runtime_revision = 'onnxruntime-1.23.2-cpu/tokenizers-0.22.1/numpy-2.2.6'
$$;

CREATE FUNCTION evidence_hybrid_configuration()
RETURNS jsonb LANGUAGE sql IMMUTABLE SET search_path FROM CURRENT AS $$
  SELECT '{
    "format":"evidenceos-hybrid-v1", "lexical_tokenizer":"nfkc-casefold-word-v1/ucd-15.0.0",
    "bm25_k1":1.2, "bm25_b":0.75, "rrf_k":60, "rrf_depth":50,
    "dense":"masked-mean-l2-float32-cosine-v1", "max_wordpieces":256,
    "batch_size":8, "threads":2, "dimension":384
  }'::jsonb
$$;

CREATE FUNCTION evidence_valid_index_embedding(embedding bytea)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
DECLARE
  offset_bytes integer;
  upper_bits integer;
  exponent_bits integer;
  fraction_bits integer;
  squared_norm double precision := 0;
BEGIN
  IF octet_length(embedding) <> 1536 THEN RETURN false; END IF;
  -- Decode the magnitude of each little-endian IEEE 754 binary32 component.
  -- Subnormals contribute less than double-precision rounding at unit norm.
  FOR component IN 0..383 LOOP
    offset_bytes := component * 4;
    upper_bits := get_byte(embedding, offset_bytes + 2);
    exponent_bits := ((get_byte(embedding, offset_bytes + 3) & 127) << 1) | (upper_bits >> 7);
    IF exponent_bits = 255 OR exponent_bits > 127 THEN RETURN false; END IF;
    CONTINUE WHEN exponent_bits = 0;
    fraction_bits := ((upper_bits & 127) << 16) | (get_byte(embedding, offset_bytes + 1) << 8)
      | get_byte(embedding, offset_bytes);
    squared_norm := squared_norm + power(1 + fraction_bits / 8388608.0::double precision, 2)
      * power(2.0::double precision, 2 * (exponent_bits - 127));
  END LOOP;
  RETURN abs(sqrt(squared_norm) - 1) <= 0.00002;
END;
$$;

CREATE FUNCTION evidence_index_job(tenant uuid, job uuid)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT evidence_ingestion_job(j)
  FROM job_runs j JOIN evidence_collections c
    ON (c.tenant_id, c.id) = (j.tenant_id, (j.payload->>'collection')::uuid)
  WHERE (j.tenant_id, j.id) = (tenant, job) AND j.kind = 'index_build' AND c.deleted_at IS NULL
    AND NOT EXISTS (
      SELECT FROM jsonb_array_elements_text(j.payload->'versions') AS input(version_id)
      WHERE NOT EXISTS (
        SELECT FROM evidence_document_versions v JOIN evidence_documents d
          ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
        WHERE (v.tenant_id, v.id) = (tenant, input.version_id::uuid)
          AND d.collection_id = c.id AND d.deleted_at IS NULL AND v.status = 'ready'
      )
    )
$$;

CREATE FUNCTION evidence_index_mutate(session_hash text, csrf text, tenant uuid, collection uuid,
  versions uuid[], model uuid, chunker text, revision uuid, idem_key text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  operation_name text := CASE WHEN revision IS NULL THEN 'rebuild_index' ELSE 'promote_index' END;
  fingerprint text;
  replay idempotency_records%ROWTYPE;
  idx evidence_index_revisions%ROWTYPE;
  job uuid;
  response jsonb;
  sources jsonb;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  IF revision IS NOT NULL AND NOT EXISTS (
    SELECT FROM memberships WHERE (tenant_id, user_id) = (tenant, actor) AND role = 'owner'
  ) THEN RETURN '{"error":"owner_required"}'; END IF;

  SELECT array_agg(v ORDER BY v) INTO versions FROM unnest(versions) v;
  IF revision IS NULL AND (coalesce(cardinality(versions), 0) NOT BETWEEN 1 AND 500
      OR cardinality(versions) IS DISTINCT FROM (SELECT count(DISTINCT v)::int FROM unnest(versions) v)
      OR model IS DISTINCT FROM evidence_minilm_id(tenant)
      OR chunker IS DISTINCT FROM 'section-characters-v1') THEN
    RETURN '{"error":"invalid_index_input"}';
  END IF;

  PERFORM 1 FROM evidence_collections c
    WHERE (c.tenant_id, c.id) = (tenant, collection) AND c.deleted_at IS NULL FOR UPDATE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  fingerprint := encode(sha256(convert_to(
    jsonb_build_array(collection, versions, model, chunker, revision)::text, 'UTF8')), 'hex');
  PERFORM pg_advisory_xact_lock(hashtextextended(
    jsonb_build_array(tenant, actor, operation_name, idem_key)::text, 0));
  SELECT * INTO replay FROM idempotency_records r WHERE
    (r.tenant_id, r.principal_id, r.operation, r.key) = (tenant, actor, operation_name, idem_key);
  IF FOUND THEN
    IF replay.request_hash <> fingerprint THEN RETURN '{"error":"idempotency_conflict"}'; END IF;
    IF replay.expires_at <= clock_timestamp() THEN RETURN '{"error":"idempotency_expired"}'; END IF;
  END IF;

  IF revision IS NULL THEN
    PERFORM evidence_lock_index_sources(tenant, collection, versions);
    IF (SELECT count(DISTINCT i.version_id) FROM evidence_index_inputs(tenant, collection, versions, chunker) i)
        <> cardinality(versions) THEN RETURN '{"error":"not_found"}'; END IF;
    IF replay.id IS NOT NULL THEN RETURN replay.response_body; END IF;
    IF (SELECT count(*) FROM (SELECT 1 FROM evidence_index_inputs(tenant, collection, versions, chunker)
                            LIMIT 2001) bounded) > 2000 THEN
      RETURN '{"error":"index_size"}';
    END IF;
    revision := gen_random_uuid();
    INSERT INTO job_runs (tenant_id, kind, requested_by, payload, progress_detail)
      VALUES (tenant, 'index_build', actor, jsonb_build_object('collection', collection,
        'versions', versions, 'model', model, 'chunker', chunker, 'revision', revision), '{"phase":"queued"}')
      RETURNING id INTO job;
    response := jsonb_build_object('resource_id', revision, 'job_id', job, 'status', 'queued');
  ELSE
    SELECT * INTO idx FROM evidence_index_revisions r
      WHERE (r.tenant_id, r.collection_id, r.id) = (tenant, collection, revision);
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    IF idx.configuration->>'format' IS DISTINCT FROM 'evidenceos-hybrid-v1' OR
       (replay.id IS NULL AND idx.state <> 'ready') OR idx.state IN ('failed', 'deleted') THEN
      RETURN '{"error":"index_not_ready"}';
    END IF;
    SELECT array_agg(m.document_version_id ORDER BY m.document_version_id) INTO versions
    FROM evidence_index_members m WHERE (m.tenant_id, m.index_revision_id) = (tenant, revision);
    chunker := idx.configuration->>'chunker_revision';
    PERFORM evidence_lock_index_sources(tenant, collection, versions);
    sources := evidence_index_source_manifest(tenant, collection, versions, chunker);
    IF sources IS NULL OR jsonb_array_length(sources) <> cardinality(versions)
       OR sources IS DISTINCT FROM idx.configuration->'sources'
       OR idx.configuration - ARRAY['sources', 'chunker_revision', 'chunk_count', 'artifact_sha256',
                                    'model', 'source_artifacts']
          IS DISTINCT FROM evidence_hybrid_configuration()
       OR evidence_index_model(tenant, idx.embedding_model_id) IS DISTINCT FROM idx.configuration->'model'
       OR NOT EXISTS (
         SELECT FROM stored_files f WHERE (f.tenant_id, f.id) = (tenant, idx.artifact_file_id)
           AND f.status = 'available' AND f.deleted_at IS NULL
           AND f.sha256 = idx.configuration->>'artifact_sha256'
           AND f.sha256 = evidence_index_artifact_hash(tenant, revision, NULL)
       ) OR encode(sha256(convert_to(idx.configuration::text, 'UTF8')), 'hex') <> idx.manifest_sha256
       OR encode(sha256(convert_to(sources::text, 'UTF8')), 'hex') <> idx.corpus_sha256
       OR (SELECT count(*) FROM evidence_index_chunks a
           WHERE (a.tenant_id, a.index_revision_id) = (tenant, revision))
          <> (SELECT count(*) FROM evidence_index_inputs(tenant, collection, versions, chunker))
       OR EXISTS (
         SELECT FROM evidence_index_inputs(tenant, collection, versions, chunker) i
         WHERE NOT EXISTS (SELECT FROM evidence_index_chunks a
           WHERE (a.tenant_id, a.index_revision_id, a.document_version_id, a.chunk_id, a.source_chunk_sha256)
             = (tenant, revision, i.version_id, i.chunk_id, i.source_chunk_sha256))
       ) THEN RETURN '{"error":"index_incomplete"}'; END IF;
    IF replay.id IS NOT NULL THEN RETURN replay.response_body; END IF;

    UPDATE evidence_index_revisions SET state = 'superseded'
      WHERE (tenant_id, collection_id) = (tenant, collection) AND state = 'active';
    UPDATE evidence_index_revisions SET state = 'active'
      WHERE (tenant_id, id) = (tenant, revision);
    INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
      VALUES (tenant, actor, 'index.promoted', 'index', revision, gen_random_uuid());
    response := jsonb_build_object('id', revision, 'tenant_id', tenant, 'kind', 'index',
      'data', jsonb_build_object('state', 'active', 'manifest_sha256', idx.manifest_sha256));
  END IF;

  INSERT INTO idempotency_records
    (tenant_id, principal_id, operation, key, request_hash, response_status, response_body, expires_at)
  VALUES (tenant, actor, operation_name, idem_key, fingerprint,
    CASE WHEN operation_name = 'rebuild_index' THEN 202 ELSE 200 END, response,
    clock_timestamp() + interval '30 days');
  RETURN response;
END;
$$;

CREATE FUNCTION evidence_index_job_end(j job_runs, final_status text, code text, report jsonb)
RETURNS void LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  UPDATE job_attempts SET finished_at = clock_timestamp(),
    outcome = CASE WHEN final_status = 'dead_letter' THEN 'lease_expired' ELSE final_status END,
    error_code = code
    WHERE (tenant_id, job_id, lease_token) = (j.tenant_id, j.id, j.lease_token) AND finished_at IS NULL;
  UPDATE job_runs SET status = final_status,
    progress = CASE WHEN final_status = 'succeeded' THEN 100 ELSE 0 END,
    progress_detail = jsonb_build_object('phase', final_status), result = report, error_code = code,
    lease_token = NULL, lease_expires_at = NULL, updated_at = clock_timestamp()
    WHERE (tenant_id, id) = (j.tenant_id, j.id);
END;
$$;

CREATE FUNCTION evidence_index_job_eligible(j job_runs)
RETURNS boolean LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  PERFORM 1 FROM memberships m JOIN users u ON u.id = m.user_id
  WHERE (m.tenant_id, m.user_id) = (j.tenant_id, j.requested_by)
    AND m.active AND m.role IN ('owner', 'editor') AND u.disabled_at IS NULL FOR SHARE OF m, u;
  IF NOT FOUND THEN RETURN false; END IF;
  PERFORM 1 FROM evidence_collections c
    WHERE (c.tenant_id, c.id) = (j.tenant_id, (j.payload->>'collection')::uuid)
      AND c.deleted_at IS NULL FOR SHARE;
  RETURN FOUND;
END;
$$;

CREATE FUNCTION evidence_claim_index(worker text, worker_key text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  tenant uuid;
  j job_runs%ROWTYPE;
  versions uuid[];
  inputs jsonb;
BEGIN
  PERFORM evidence_require_ingestion_worker(worker_key);
  FOR tenant IN SELECT id FROM tenants ORDER BY hashtextextended(id::text, txid_current()::bigint) LOOP
    PERFORM set_config('app.tenant_id', tenant::text, true);
    SELECT * INTO j FROM job_runs
    WHERE tenant_id = tenant AND kind = 'index_build'
      AND ((status = 'queued' AND available_at <= clock_timestamp())
        OR (status = 'running' AND lease_expires_at <= clock_timestamp()))
    ORDER BY available_at, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED;
    CONTINUE WHEN NOT FOUND;
    IF NOT evidence_index_job_eligible(j) THEN
      PERFORM evidence_index_job_end(j, 'failed', 'scope_unavailable', NULL);
      RETURN '{"settled":true}';
    END IF;
    IF j.attempt_count >= j.max_attempts THEN
      PERFORM evidence_index_job_end(j, 'dead_letter', 'lease_exhausted', NULL);
      RETURN '{"settled":true}';
    END IF;
    SELECT array_agg(v::uuid) INTO versions FROM jsonb_array_elements_text(j.payload->'versions') v;
    PERFORM evidence_lock_index_sources(tenant, (j.payload->>'collection')::uuid, versions);
    SELECT jsonb_agg(to_jsonb(i) ORDER BY i.chunk_id) INTO inputs
    FROM (SELECT * FROM evidence_index_inputs(tenant, (j.payload->>'collection')::uuid,
          versions, j.payload->>'chunker') LIMIT 2001) i;
    IF inputs IS NULL OR jsonb_array_length(inputs) > 2000 OR cardinality(versions) <>
        (SELECT count(DISTINCT i->>'version_id') FROM jsonb_array_elements(inputs) i) THEN
      PERFORM evidence_index_job_end(j, 'failed', 'scope_unavailable', NULL);
      RETURN '{"settled":true}';
    END IF;
    UPDATE job_attempts SET finished_at = clock_timestamp(), outcome = 'lease_expired'
      WHERE (tenant_id, job_id, lease_token) = (tenant, j.id, j.lease_token) AND finished_at IS NULL;
    UPDATE job_runs SET status = 'running', progress_detail = '{"phase":"embedding"}',
      attempt_count = attempt_count + 1, lease_token = gen_random_uuid(),
      lease_expires_at = clock_timestamp() + interval '15 minutes', updated_at = clock_timestamp()
      WHERE (tenant_id, id) = (tenant, j.id) RETURNING * INTO j;
    INSERT INTO job_attempts (tenant_id, job_id, attempt_no, lease_token, worker_id)
      VALUES (tenant, j.id, j.attempt_count, j.lease_token, worker);
    RETURN jsonb_build_object('tenant', tenant, 'job', j.id, 'lease', j.lease_token, 'inputs', inputs);
  END LOOP;
  RETURN NULL;
END;
$$;

CREATE FUNCTION evidence_finish_index(tenant uuid, job uuid, lease uuid, build jsonb, worker_key text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  j job_runs%ROWTYPE;
  collection uuid;
  versions uuid[];
  revision uuid;
  model uuid;
  chunker text;
  sources jsonb;
  config jsonb;
  model_info jsonb;
  artifact_hash text;
  file_id uuid := gen_random_uuid();
  written integer;
  expected integer;
BEGIN
  PERFORM evidence_require_ingestion_worker(worker_key);
  PERFORM set_config('app.tenant_id', tenant::text, true);
  SELECT * INTO j FROM job_runs WHERE (tenant_id, id, lease_token) = (tenant, job, lease)
    AND kind = 'index_build' AND status = 'running' AND lease_expires_at > clock_timestamp() FOR UPDATE;
  IF NOT FOUND OR j.lease_expires_at <= clock_timestamp() THEN RETURN NULL; END IF;
  IF NOT evidence_index_job_eligible(j) THEN
    PERFORM evidence_index_job_end(j, 'failed', 'scope_unavailable', NULL);
    RETURN '{"status":"failed"}';
  END IF;
  IF build->>'error' = 'model_unavailable' THEN
    PERFORM evidence_index_job_end(j, 'failed', 'model_unavailable', NULL);
    RETURN '{"status":"failed"}';
  END IF;

  collection := (j.payload->>'collection')::uuid;
  revision := (j.payload->>'revision')::uuid;
  model := (j.payload->>'model')::uuid;
  chunker := j.payload->>'chunker';
  SELECT array_agg(v::uuid ORDER BY v::uuid) INTO versions FROM jsonb_array_elements_text(j.payload->'versions') v;
  PERFORM evidence_lock_index_sources(tenant, collection, versions);
  sources := evidence_index_source_manifest(tenant, collection, versions, chunker);
  SELECT count(*) INTO expected FROM evidence_index_inputs(tenant, collection, versions, chunker);
  IF expected NOT BETWEEN 1 AND 2000
     OR jsonb_array_length(CASE WHEN jsonb_typeof(build->'chunks') = 'array' THEN build->'chunks' END)
          IS DISTINCT FROM expected
     OR (SELECT count(DISTINCT s->>'version_id') FROM jsonb_array_elements(sources) s)
          <> cardinality(versions)
     OR build->'configuration' IS DISTINCT FROM evidence_hybrid_configuration() THEN
    PERFORM evidence_index_job_end(j, 'failed', 'index_incomplete', NULL);
    RETURN '{"status":"failed"}';
  END IF;

  -- Use a subtransaction to retire malformed builds without leaving partial rows.
  BEGIN
    INSERT INTO evidence_model_artifacts (id, tenant_id, kind, name, revision, file_sha256,
      tokenizer_revision, runtime_revision, source_url, license_notice, status)
    VALUES (model, tenant, 'embedding', 'sentence-transformers/all-MiniLM-L6-v2',
      '1110a243fdf4706b3f48f1d95db1a4f5529b4d41',
      '6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452',
      'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037',
      'onnxruntime-1.23.2-cpu/tokenizers-0.22.1/numpy-2.2.6',
      'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41',
      'Apache-2.0', 'registered') ON CONFLICT (id) DO NOTHING;
    model_info := evidence_index_model(tenant, model);
    IF model_info IS NULL THEN RAISE check_violation; END IF;
    INSERT INTO stored_files (id, tenant_id, storage_key, sha256, mime_type, size_bytes, status, created_by)
      VALUES (file_id, tenant, 'index:' || revision, repeat('0', 64),
        'application/vnd.evidenceos.index', 0, 'quarantined', j.requested_by);
    INSERT INTO evidence_index_revisions (id, tenant_id, collection_id, embedding_model_id, corpus_sha256,
        manifest_sha256, artifact_file_id, configuration, state)
      VALUES (revision, tenant, collection, model, encode(sha256(convert_to(sources::text, 'UTF8')), 'hex'),
        repeat('0', 64), file_id, '{}', 'building');
    INSERT INTO evidence_index_members (tenant_id, index_revision_id, document_version_id)
      SELECT tenant, revision, unnest(versions);
    INSERT INTO evidence_index_chunks (tenant_id, index_revision_id, document_version_id, chunk_id,
        source_chunk_sha256, terms, embedding)
    SELECT tenant, revision, i.version_id, i.chunk_id, i.source_chunk_sha256, p.terms, decode(p.embedding, 'base64')
    FROM jsonb_to_recordset(build->'chunks')
      AS p(chunk_id uuid, source_chunk_sha256 text, terms jsonb, embedding text)
    JOIN evidence_index_inputs(tenant, collection, versions, chunker) i USING (chunk_id, source_chunk_sha256)
    WHERE evidence_valid_index_embedding(decode(p.embedding, 'base64'))
      AND NOT EXISTS (
        SELECT FROM jsonb_each(p.terms) term
        WHERE jsonb_typeof(term.value) <> 'number' OR term.value::text !~ '^[1-9][0-9]*$'
      );
    GET DIAGNOSTICS written = ROW_COUNT;
    IF written <> expected THEN RAISE check_violation; END IF;

    artifact_hash := evidence_index_artifact_hash(tenant, revision, NULL);
    config := build->'configuration' || jsonb_build_object('sources', sources, 'chunker_revision', chunker,
      'chunk_count', written, 'artifact_sha256', artifact_hash, 'model', model_info,
      'source_artifacts', (SELECT jsonb_object_agg(v, evidence_index_artifact_hash(tenant, revision, ARRAY[v]))
                           FROM unnest(versions) v));
    UPDATE stored_files SET sha256 = artifact_hash, size_bytes = (
      SELECT sum(octet_length(a.embedding) + octet_length(a.terms::text)) FROM evidence_index_chunks a
      WHERE (a.tenant_id, a.index_revision_id) = (tenant, revision)
    ), status = 'available' WHERE (tenant_id, id) = (tenant, file_id);
    UPDATE evidence_index_revisions SET configuration = config,
      manifest_sha256 = encode(sha256(convert_to(config::text, 'UTF8')), 'hex'), state = 'ready'
      WHERE (tenant_id, id) = (tenant, revision);
  EXCEPTION WHEN integrity_constraint_violation OR data_exception THEN
    PERFORM evidence_index_job_end(j, 'failed', 'index_incomplete', NULL);
    RETURN '{"status":"failed"}';
  END;
  PERFORM evidence_index_job_end(j, 'succeeded', NULL, jsonb_build_object('index_revision_id', revision));
  RETURN '{"status":"succeeded"}';
END;
$$;

CREATE FUNCTION evidence_read_index(session_hash text, tenant uuid, collection uuid, revision uuid,
  versions uuid[], include_candidates boolean, include_vectors boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  idx evidence_index_revisions%ROWTYPE;
  artifact_sha text;
  model_info jsonb;
  requested_sources jsonb;
  rows jsonb;
  expected integer;
  matched integer;
BEGIN
  PERFORM evidence_bind_tenant(session_hash, tenant);
  IF coalesce(cardinality(versions), 0) NOT BETWEEN 1 AND 40 OR
     cardinality(versions) <> (SELECT count(DISTINCT v) FROM unnest(versions) v) THEN
    RETURN NULL;
  END IF;
  SELECT r.* INTO idx FROM evidence_index_revisions r
  JOIN evidence_collections c ON (c.tenant_id, c.id) = (r.tenant_id, r.collection_id)
  WHERE (r.tenant_id, r.collection_id) = (tenant, collection) AND c.deleted_at IS NULL
    AND ((revision IS NULL AND r.state = 'active') OR
      (r.id = revision AND r.state IN ('active', 'superseded', 'ready')))
    AND r.configuration->>'format' = 'evidenceos-hybrid-v1';
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT f.sha256 INTO artifact_sha FROM stored_files f
  WHERE (f.tenant_id, f.id) = (tenant, idx.artifact_file_id)
    AND f.status = 'available' AND f.deleted_at IS NULL;
  model_info := evidence_index_model(tenant, idx.embedding_model_id);
  IF artifact_sha IS NULL OR model_info IS NULL OR artifact_sha <> idx.configuration->>'artifact_sha256'
     OR model_info IS DISTINCT FROM idx.configuration->'model'
     OR encode(sha256(convert_to((idx.configuration->'sources')::text, 'UTF8')), 'hex')
        IS DISTINCT FROM idx.corpus_sha256
     OR encode(sha256(convert_to(idx.configuration::text, 'UTF8')), 'hex') <> idx.manifest_sha256 THEN
    RETURN NULL;
  END IF;
  SELECT jsonb_agg(s ORDER BY s->>'version_id') INTO requested_sources
    FROM jsonb_array_elements(idx.configuration->'sources') s WHERE (s->>'version_id')::uuid = ANY(versions);
  IF requested_sources IS NULL OR requested_sources IS DISTINCT FROM evidence_index_source_manifest(
       tenant, collection, versions, idx.configuration->>'chunker_revision'
     ) OR cardinality(versions) <> (SELECT count(DISTINCT s->>'version_id')
                                      FROM jsonb_array_elements(requested_sources) s)
     OR EXISTS (
       SELECT FROM unnest(versions) v
       WHERE evidence_index_artifact_hash(tenant, idx.id, ARRAY[v])
         IS DISTINCT FROM idx.configuration->'source_artifacts'->>v::text
     ) THEN
    RETURN NULL;
  END IF;

  SELECT count(*) INTO expected FROM evidence_index_inputs(tenant, collection, versions,
    idx.configuration->>'chunker_revision');
  SELECT count(*), jsonb_agg(jsonb_build_object(
    'chunk_id', i.chunk_id, 'section_id', i.section_id, 'version_id', i.version_id,
    'anchor', i.anchor, 'source_sha256', i.source_sha256, 'passage', i.content, 'terms', a.terms,
    'embedding', CASE WHEN include_vectors THEN encode(a.embedding, 'base64') END
  ) ORDER BY i.chunk_id) FILTER (WHERE include_candidates) INTO matched, rows
  FROM evidence_index_inputs(tenant, collection, versions, idx.configuration->>'chunker_revision') i
  JOIN evidence_index_chunks a ON (a.tenant_id, a.index_revision_id, a.document_version_id,
    a.chunk_id, a.source_chunk_sha256) = (tenant, idx.id, i.version_id, i.chunk_id, i.source_chunk_sha256);
  IF expected = 0 OR expected <> matched THEN RETURN NULL; END IF;
  RETURN jsonb_build_object('index_revision_id', idx.id, 'corpus_sha256', idx.corpus_sha256,
    'manifest_sha256', idx.manifest_sha256, 'artifact_sha256', artifact_sha, 'model', model_info,
    'configuration', idx.configuration - ARRAY['sources', 'model', 'source_artifacts'],
    'sources', requested_sources, 'candidates', rows);
END;
$$;

REVOKE ALL ON FUNCTION evidence_minilm_id(uuid),
  evidence_index_inputs(uuid, uuid, uuid[], text), evidence_lock_index_sources(uuid, uuid, uuid[]),
  evidence_index_source_manifest(uuid, uuid, uuid[], text), evidence_index_artifact_hash(uuid, uuid, uuid[]),
  evidence_index_model(uuid, uuid), evidence_hybrid_configuration(),
  evidence_valid_index_embedding(bytea), evidence_index_job(uuid, uuid),
  evidence_index_mutate(text, text, uuid, uuid, uuid[], uuid, text, uuid, text),
  evidence_index_job_end(job_runs, text, text, jsonb), evidence_index_job_eligible(job_runs),
  evidence_claim_index(text, text), evidence_finish_index(uuid, uuid, uuid, jsonb, text),
  evidence_read_index(text, uuid, uuid, uuid, uuid[], boolean, boolean)
  FROM PUBLIC, :"runtime_role";
GRANT EXECUTE ON FUNCTION evidence_minilm_id(uuid), evidence_index_job(uuid, uuid),
  evidence_index_mutate(text, text, uuid, uuid, uuid[], uuid, text, uuid, text),
  evidence_claim_index(text, text), evidence_finish_index(uuid, uuid, uuid, jsonb, text),
  evidence_read_index(text, uuid, uuid, uuid, uuid[], boolean, boolean) TO :"runtime_role";
