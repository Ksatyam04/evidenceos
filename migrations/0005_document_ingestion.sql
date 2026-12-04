-- Store quarantine bytes in the same transaction as the shared file and job.
-- The API login can never select these bytes, including after publication.
CREATE TABLE evidence_upload_bytes (
  tenant_id uuid NOT NULL,
  file_id uuid NOT NULL,
  content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 10485760),
  PRIMARY KEY (tenant_id, file_id),
  FOREIGN KEY (tenant_id, file_id) REFERENCES stored_files(tenant_id, id)
);

CREATE TABLE evidence_ingestions (
  tenant_id uuid NOT NULL,
  job_id uuid NOT NULL,
  version_id uuid NOT NULL,
  filename text NOT NULL CHECK (length(filename) BETWEEN 1 AND 255),
  PRIMARY KEY (tenant_id, job_id),
  UNIQUE (tenant_id, version_id),
  FOREIGN KEY (tenant_id, job_id) REFERENCES job_runs(tenant_id, id),
  FOREIGN KEY (tenant_id, version_id) REFERENCES evidence_document_versions(tenant_id, id)
);

-- The worker shares the native runtime login. A separate local capability
-- grants access only to these ingestion operations, without database ownership.
CREATE TABLE evidence_ingestion_worker_key (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  key_sha256 text NOT NULL CHECK (key_sha256 ~ '^[0-9a-f]{64}$')
);
REVOKE ALL ON evidence_ingestion_worker_key FROM PUBLIC, :"runtime_role";

CREATE FUNCTION evidence_require_ingestion_worker(worker_key text)
RETURNS void LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  IF worker_key IS NULL OR worker_key !~ '^[A-Za-z0-9_-]{43}$' OR NOT EXISTS (
    SELECT FROM evidence_ingestion_worker_key
    WHERE key_sha256 = encode(sha256(convert_to(worker_key, 'UTF8')), 'hex')
  ) THEN
    RAISE EXCEPTION 'ingestion worker credential required' USING ERRCODE = '42501';
  END IF;
END;
$$;

SELECT format(
  'ALTER TABLE %1$I ENABLE ROW LEVEL SECURITY;
   ALTER TABLE %1$I FORCE ROW LEVEL SECURITY;
   CREATE POLICY tenant_isolation ON %1$I USING
     (tenant_id = nullif(current_setting(''app.tenant_id'', true), '''')::uuid);
   REVOKE ALL ON TABLE %1$I FROM PUBLIC, %2$I',
  relation, :'runtime_role'
) FROM unnest(ARRAY['evidence_upload_bytes', 'evidence_ingestions']) AS relation
\gexec
CREATE POLICY active_membership ON evidence_ingestions AS RESTRICTIVE TO :"runtime_role"
  USING ((SELECT EXISTS (SELECT 1 FROM evidence_active_membership())));
GRANT SELECT ON evidence_ingestions TO :"runtime_role";

CREATE INDEX evidence_ingestion_queued ON job_runs (tenant_id, available_at, created_at, id)
  WHERE kind = 'document_ingestion' AND status = 'queued';
CREATE INDEX evidence_ingestion_running ON job_runs (tenant_id, lease_expires_at)
  WHERE kind = 'document_ingestion' AND status = 'running';

CREATE FUNCTION evidence_ingestion_editor(session_hash text, csrf text, tenant uuid)
RETURNS uuid LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE actor uuid;
BEGIN
  PERFORM set_config('app.tenant_id', tenant::text, true);
  SELECT m.user_id INTO actor
  FROM auth_sessions s JOIN users u ON u.id = s.user_id
  JOIN memberships m ON m.user_id = u.id AND m.tenant_id = tenant
  WHERE s.token_hash = session_hash AND s.csrf_hash = csrf
    AND s.revoked_at IS NULL AND s.expires_at > clock_timestamp()
    AND u.disabled_at IS NULL AND m.active AND m.role IN ('owner', 'editor')
  FOR SHARE OF s, u, m;
  RETURN actor;
END;
$$;

CREATE FUNCTION evidence_ingestion_event(tenant uuid, job uuid)
RETURNS void LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  -- Serial allocation within a tenant also serializes commit order. A cursor
  -- can never advance beyond an earlier, still-uncommitted event.
  PERFORM pg_advisory_xact_lock(hashtextextended('evidence-ingestion-events:' || tenant, 0));
  INSERT INTO tenant_events (tenant_id, topic, payload, created_at)
  SELECT j.tenant_id, 'job.progress',
    jsonb_build_object('job_id', j.id, 'version_id', i.version_id, 'document_id', v.document_id,
      'status', j.status, 'phase', j.progress_detail->>'phase',
      'attempt_count', j.attempt_count, 'error_code', j.error_code), clock_timestamp()
  FROM job_runs j JOIN evidence_ingestions i ON (i.tenant_id, i.job_id) = (j.tenant_id, j.id)
  JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (i.tenant_id, i.version_id)
  WHERE (j.tenant_id, j.id) = (tenant, job);
END;
$$;

CREATE FUNCTION evidence_enqueue_upload(
  session_hash text, csrf text, tenant uuid, collection uuid, document uuid,
  parent uuid, upload jsonb, bytes bytea, idem_key text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  replay idempotency_records%ROWTYPE;
  operation_name text := CASE WHEN document IS NULL THEN 'upload_document' ELSE 'upload_version' END;
  file_hash text := encode(sha256(bytes), 'hex');
  request_hash text := encode(sha256(convert_to(
    jsonb_build_array(collection, document, parent, upload - 'parser_revision', file_hash)::text, 'UTF8')), 'hex');
  parent_row evidence_document_versions%ROWTYPE;
  doc uuid := document;
  doc_collection uuid;
  file_id uuid := gen_random_uuid();
  version uuid := gen_random_uuid();
  job uuid := gen_random_uuid();
  accepted jsonb;
  policy jsonb;
  next_sequence integer := 1;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  IF octet_length(bytes) NOT BETWEEN 1 AND 10485760 OR bytes IS NULL
     OR upload->>'rights_confirmed' IS DISTINCT FROM 'true'
     OR coalesce(length(btrim(upload->>'source_notice')), 0) NOT BETWEEN 1 AND 4000
     OR coalesce(length(btrim(upload->>'title')), 0) NOT BETWEEN 1 AND 240
     OR coalesce(length(btrim(upload->>'version_label')), 0) NOT BETWEEN 1 AND 80
     OR coalesce(length(upload->>'filename'), 0) NOT BETWEEN 1 AND 255
     OR coalesce(upload->>'mime_type', '') NOT IN ('text/html', 'text/markdown', 'text/plain')
     OR coalesce(length(upload->>'parser_revision'), 0) NOT BETWEEN 1 AND 80 THEN
    RETURN '{"error":"invalid_input"}';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(
    jsonb_build_array(tenant, actor, operation_name, idem_key)::text, 0));
  IF document IS NULL THEN
    doc_collection := collection;
  ELSE
    SELECT d.collection_id INTO doc_collection FROM evidence_documents d
    WHERE (d.tenant_id, d.id) = (tenant, document) AND d.deleted_at IS NULL
      AND d.source_kind = 'upload' FOR UPDATE;
  END IF;
  SELECT c.source_policy INTO policy FROM evidence_collections c
  WHERE (c.tenant_id, c.id) = (tenant, doc_collection) AND c.deleted_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;

  SELECT * INTO replay FROM idempotency_records r
  WHERE (r.tenant_id, r.principal_id, r.operation, r.key) = (tenant, actor, operation_name, idem_key);
  IF FOUND THEN
    IF replay.request_hash <> request_hash THEN RETURN '{"error":"idempotency_conflict"}'; END IF;
    IF replay.expires_at <= clock_timestamp() THEN RETURN '{"error":"idempotency_expired"}'; END IF;
    IF NOT EXISTS (SELECT 1 FROM evidence_document_versions v
         JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
         WHERE v.tenant_id = tenant AND v.id = (replay.response_body->>'resource_id')::uuid
           AND v.status <> 'deleted' AND d.deleted_at IS NULL) THEN
      RETURN '{"error":"not_found"}';
    END IF;
    RETURN replay.response_body;
  END IF;
  IF policy->'uploads' IS DISTINCT FROM 'true'::jsonb THEN RETURN '{"error":"uploads_disabled"}'; END IF;

  IF document IS NULL THEN
    INSERT INTO evidence_documents (tenant_id, collection_id, title, source_kind)
    VALUES (tenant, collection, upload->>'title', 'upload') RETURNING id INTO doc;
  ELSE
    SELECT * INTO parent_row FROM evidence_document_versions v
    WHERE (v.tenant_id, v.document_id) = (tenant, doc) AND v.status <> 'deleted'
    ORDER BY v.sequence_no DESC LIMIT 1;
    IF parent_row.id IS DISTINCT FROM parent OR parent IS NULL THEN
      RETURN '{"error":"stale_parent"}';
    END IF;
    IF EXISTS (SELECT 1 FROM evidence_document_versions v
        WHERE (v.tenant_id, v.document_id, v.version_label) = (tenant, doc, upload->>'version_label')) THEN
      RETURN '{"error":"duplicate_version"}';
    END IF;
    SELECT max(v.sequence_no) + 1 INTO next_sequence FROM evidence_document_versions v
    WHERE (v.tenant_id, v.document_id) = (tenant, doc);
  END IF;

  INSERT INTO stored_files (id, tenant_id, storage_key, sha256, mime_type, size_bytes, status, created_by)
  VALUES (file_id, tenant, 'uploads/' || file_id, file_hash, upload->>'mime_type', octet_length(bytes),
          'quarantined', actor);
  INSERT INTO evidence_upload_bytes VALUES (tenant, file_id, bytes);
  INSERT INTO evidence_document_versions (id, tenant_id, document_id, version_label, sequence_no,
    stored_file_id, source_sha256, source_notice, rights_declared_by, parser_revision, status)
  VALUES (version, tenant, doc, upload->>'version_label', next_sequence,
          file_id, file_hash, upload->>'source_notice', actor, upload->>'parser_revision', 'queued');
  INSERT INTO job_runs (id, tenant_id, kind, payload, progress_detail, requested_by)
  VALUES (job, tenant, 'document_ingestion', jsonb_build_object('version_id', version),
          '{"phase":"queued"}', actor);
  INSERT INTO evidence_ingestions VALUES (tenant, job, version, upload->>'filename');
  accepted := jsonb_build_object('resource_id', version, 'document_id', doc, 'job_id', job, 'status', 'queued');
  INSERT INTO idempotency_records (tenant_id, principal_id, operation, key, request_hash,
                                   response_status, response_body, expires_at)
  VALUES (tenant, actor, operation_name, idem_key, request_hash, 202, accepted, clock_timestamp() + interval '30 days');
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
  VALUES (tenant, actor, operation_name, 'source_version', version, gen_random_uuid());
  PERFORM evidence_ingestion_event(tenant, job);
  RETURN accepted;
END;
$$;

CREATE FUNCTION evidence_ingestion_job(j job_runs)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT jsonb_build_object('id', j.id, 'tenant_id', j.tenant_id, 'kind', j.kind,
    'status', j.status, 'progress', j.progress, 'phase', j.progress_detail->>'phase',
    'attempt_count', j.attempt_count, 'result', j.result, 'error_code', j.error_code);
$$;

CREATE FUNCTION evidence_ingestion_end(j job_runs, final_status text, code text, report jsonb)
RETURNS jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
  version evidence_document_versions%ROWTYPE;
  final_phase text := CASE final_status WHEN 'succeeded' THEN 'ready'
    WHEN 'cancelled' THEN 'cancelled' ELSE 'failed' END;
BEGIN
  SELECT v.* INTO STRICT version FROM evidence_document_versions v
  JOIN evidence_ingestions i ON (i.tenant_id, i.version_id) = (v.tenant_id, v.id)
  WHERE (i.tenant_id, i.job_id) = (j.tenant_id, j.id);
  IF final_status <> 'succeeded' THEN
    DELETE FROM evidence_upload_bytes WHERE (tenant_id, file_id) = (j.tenant_id, version.stored_file_id);
  END IF;
  UPDATE stored_files SET status = CASE final_status WHEN 'succeeded' THEN 'available' ELSE 'rejected' END
    WHERE (tenant_id, id) = (j.tenant_id, version.stored_file_id) AND status = 'quarantined';
  UPDATE evidence_document_versions SET
    status = CASE final_status WHEN 'succeeded' THEN 'ready' ELSE 'rejected' END,
    validation = coalesce(report, jsonb_build_object('error_code', code))
    WHERE (tenant_id, id) = (j.tenant_id, version.id) AND status IN ('queued', 'parsing');
  UPDATE job_attempts SET finished_at = clock_timestamp(), error_code = code,
    outcome = CASE WHEN code = 'lease_exhausted' THEN 'lease_expired'
        WHEN final_status = 'dead_letter' THEN 'failed' ELSE final_status END
    WHERE (tenant_id, job_id, lease_token) = (j.tenant_id, j.id, j.lease_token) AND finished_at IS NULL;
  UPDATE job_runs SET status = final_status, progress_detail = jsonb_build_object('phase', final_phase),
    progress = CASE final_status WHEN 'succeeded' THEN 100 ELSE 0 END,
    result = CASE final_status WHEN 'succeeded' THEN jsonb_build_object('version_id', version.id) END,
    error_code = code, lease_token = NULL, lease_expires_at = NULL, updated_at = clock_timestamp(),
    cancel_requested_at = CASE final_status WHEN 'cancelled' THEN clock_timestamp() END
    WHERE (tenant_id, id) = (j.tenant_id, j.id) RETURNING * INTO j;
  PERFORM evidence_ingestion_event(j.tenant_id, j.id);
  RETURN evidence_ingestion_job(j);
END;
$$;

CREATE FUNCTION evidence_cancel_ingestion(session_hash text, csrf text, tenant uuid, job uuid, idem_key text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  j job_runs%ROWTYPE;
  replay idempotency_records%ROWTYPE;
  request_hash text := encode(sha256(convert_to(job::text, 'UTF8')), 'hex');
  response jsonb;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(
    jsonb_build_array(tenant, actor, 'cancel_ingestion', idem_key)::text, 0));
  SELECT j0.* INTO j FROM job_runs j0
  JOIN evidence_ingestions i ON (i.tenant_id, i.job_id) = (j0.tenant_id, j0.id)
  JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (i.tenant_id, i.version_id)
  JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
  JOIN evidence_collections c ON (c.tenant_id, c.id) = (d.tenant_id, d.collection_id)
  WHERE (j0.tenant_id, j0.id) = (tenant, job) AND v.status <> 'deleted'
    AND d.deleted_at IS NULL AND c.deleted_at IS NULL
  FOR UPDATE OF j0 FOR SHARE OF v, d, c;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
  SELECT * INTO replay FROM idempotency_records r
  WHERE (r.tenant_id, r.principal_id, r.operation, r.key) = (tenant, actor, 'cancel_ingestion', idem_key);
  IF FOUND THEN
    IF replay.request_hash <> request_hash THEN RETURN '{"error":"idempotency_conflict"}'; END IF;
    IF replay.expires_at <= clock_timestamp() THEN RETURN '{"error":"idempotency_expired"}'; END IF;
    RETURN replay.response_body;
  END IF;
  IF j.status IN ('queued', 'running') THEN
    response := evidence_ingestion_end(j, 'cancelled', 'cancelled', NULL);
    INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
    VALUES (tenant, actor, 'cancel_ingestion', 'job', job, gen_random_uuid());
  ELSE
    response := evidence_ingestion_job(j);
  END IF;
  INSERT INTO idempotency_records (tenant_id, principal_id, operation, key, request_hash,
    response_status, response_body, expires_at)
  VALUES (tenant, actor, 'cancel_ingestion', idem_key, request_hash, 200, response,
          clock_timestamp() + interval '30 days');
  RETURN response;
END;
$$;

CREATE FUNCTION evidence_ingestion_eligible(j job_runs)
RETURNS boolean LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  PERFORM 1 FROM memberships m JOIN users u ON u.id = m.user_id
  WHERE (m.tenant_id, m.user_id) = (j.tenant_id, j.requested_by)
    AND m.active AND m.role IN ('owner', 'editor') AND u.disabled_at IS NULL
  FOR SHARE OF m, u;
  IF NOT FOUND THEN RETURN false; END IF;
  PERFORM 1 FROM evidence_ingestions i
  JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (i.tenant_id, i.version_id)
  JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
  JOIN evidence_collections c ON (c.tenant_id, c.id) = (d.tenant_id, d.collection_id)
  WHERE (i.tenant_id, i.job_id) = (j.tenant_id, j.id) AND v.status IN ('queued', 'parsing')
    AND d.deleted_at IS NULL AND c.deleted_at IS NULL AND c.source_policy->'uploads' = 'true'::jsonb
  FOR SHARE OF v, d, c;
  RETURN FOUND;
END;
$$;

CREATE FUNCTION evidence_claim_ingestion(worker text, worker_key text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  tenant uuid;
  j job_runs%ROWTYPE;
  upload jsonb;
BEGIN
  PERFORM evidence_require_ingestion_worker(worker_key);
  -- Rotate the first tenant on each claim so a busy tenant cannot permanently
  -- starve later tenants. Only claim a bounded job in a bound tenant context.
  FOR tenant IN SELECT id FROM tenants ORDER BY hashtextextended(id::text, txid_current()::bigint) LOOP
    PERFORM set_config('app.tenant_id', tenant::text, true);
    SELECT * INTO j FROM job_runs
    WHERE tenant_id = tenant AND kind = 'document_ingestion' AND
      ((status = 'queued' AND available_at <= clock_timestamp())
       OR (status = 'running' AND lease_expires_at <= clock_timestamp()
           AND (attempt_count >= max_attempts OR available_at <= clock_timestamp())))
    ORDER BY available_at, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED;
    CONTINUE WHEN NOT FOUND;
    IF NOT evidence_ingestion_eligible(j) THEN
      PERFORM evidence_ingestion_end(j, 'failed', 'scope_unavailable', NULL);
      RETURN '{"settled":true}';
    END IF;
    IF j.attempt_count >= j.max_attempts THEN
      PERFORM evidence_ingestion_end(j, 'dead_letter', 'lease_exhausted', NULL);
      RETURN '{"settled":true}';
    END IF;
    IF j.status = 'running' THEN
      UPDATE job_attempts SET finished_at = clock_timestamp(), outcome = 'lease_expired'
      WHERE (tenant_id, job_id, lease_token) = (tenant, j.id, j.lease_token) AND finished_at IS NULL;
    END IF;
    UPDATE job_runs SET status = 'running', progress = 0, progress_detail = '{"phase":"parsing"}',
      lease_token = gen_random_uuid(), lease_expires_at = statement_timestamp() + interval '120 seconds',
      available_at = statement_timestamp() + interval '120 seconds' +
        make_interval(secs => least(30, power(2, attempt_count)) + random()),
      attempt_count = attempt_count + 1, updated_at = clock_timestamp()
      WHERE (tenant_id, id) = (tenant, j.id) RETURNING * INTO j;
    INSERT INTO job_attempts (tenant_id, job_id, attempt_no, lease_token, worker_id)
    VALUES (tenant, j.id, j.attempt_count, j.lease_token, worker);
    UPDATE evidence_document_versions v SET status = 'parsing' FROM evidence_ingestions i
    WHERE (i.tenant_id, i.job_id) = (tenant, j.id) AND (v.tenant_id, v.id) = (i.tenant_id, i.version_id);
    PERFORM evidence_ingestion_event(tenant, j.id);
    SELECT jsonb_build_object('filename', i.filename, 'notice', v.source_notice,
      'hash', v.source_sha256, 'parser_revision', v.parser_revision, 'content', encode(b.content, 'base64'))
      INTO STRICT upload
    FROM evidence_ingestions i
    JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (i.tenant_id, i.version_id)
    LEFT JOIN evidence_upload_bytes b ON (b.tenant_id, b.file_id) = (v.tenant_id, v.stored_file_id)
    WHERE (i.tenant_id, i.job_id) = (tenant, j.id);
    RETURN upload || jsonb_build_object('tenant', tenant, 'job', j.id, 'lease', j.lease_token);
  END LOOP;
  RETURN 'null'::jsonb;
END;
$$;

CREATE FUNCTION evidence_step_ingestion(tenant uuid, job uuid, lease uuid, step text, data jsonb, worker_key text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  j job_runs%ROWTYPE;
  version evidence_document_versions%ROWTYPE;
  phase text;
  section_ids uuid[];
BEGIN
  PERFORM evidence_require_ingestion_worker(worker_key);
  PERFORM set_config('app.tenant_id', tenant::text, true);
  SELECT * INTO j FROM job_runs WHERE (tenant_id, id) = (tenant, job)
    AND kind = 'document_ingestion' AND status = 'running' AND lease_token = lease FOR UPDATE;
  IF NOT FOUND OR j.lease_expires_at <= clock_timestamp() THEN RETURN false; END IF;
  IF NOT evidence_ingestion_eligible(j) THEN
    PERFORM evidence_ingestion_end(j, 'failed', 'scope_unavailable', NULL);
    RETURN false;
  END IF;
  -- Row locks acquired while reauthorizing may have delayed the transition.
  IF j.lease_expires_at <= clock_timestamp() THEN RETURN false; END IF;
  phase := j.progress_detail->>'phase';
  IF step = 'failed' THEN
    PERFORM evidence_ingestion_end(j, 'failed', data->>'error_code', NULL);
  ELSIF (phase, step) IN (('parsing', 'chunking'), ('chunking', 'publishing')) THEN
    UPDATE job_runs SET progress_detail = jsonb_build_object('phase', step), updated_at = clock_timestamp()
    WHERE (tenant_id, id) = (tenant, job);
    PERFORM evidence_ingestion_event(tenant, job);
  ELSIF phase = 'publishing' AND step = 'ready' THEN
    SELECT v.* INTO STRICT version FROM evidence_ingestions i JOIN evidence_document_versions v
      ON (v.tenant_id, v.id) = (i.tenant_id, i.version_id)
      WHERE (i.tenant_id, i.job_id) = (tenant, job);
    IF data->>'hash' IS DISTINCT FROM version.source_sha256
       OR data->>'parser_revision' IS DISTINCT FROM version.parser_revision THEN
      PERFORM evidence_ingestion_end(j, 'failed', 'source_integrity', NULL);
      RETURN false;
    END IF;
    WITH inserted AS (
      INSERT INTO evidence_sections (tenant_id, document_version_id, ordinal, anchor, heading, content, source_sha256)
      SELECT tenant, version.id, ordinal - 1, section->>0, section->>1, section->>2, version.source_sha256
      FROM jsonb_array_elements(data->'sections') WITH ORDINALITY AS s(section, ordinal)
      RETURNING id, ordinal
    )
    SELECT array_agg(id ORDER BY ordinal) INTO section_ids FROM inserted;
    INSERT INTO evidence_chunks (tenant_id, section_id, ordinal, content, token_count, chunker_revision,
                                 tokenizer_revision)
    SELECT tenant, section_ids[(chunk->>0)::integer + 1],
      row_number() OVER (PARTITION BY chunk->>0 ORDER BY ordinal) - 1, chunk->>1, (chunk->>2)::integer,
      data->>'chunker_revision', data->>'tokenizer_revision'
    FROM jsonb_array_elements(data->'chunks') WITH ORDINALITY AS p(chunk, ordinal);
    PERFORM evidence_ingestion_end(j, 'succeeded', NULL,
      (data - 'sections' - 'chunks') || jsonb_build_object('section_count', cardinality(section_ids),
        'chunk_count', jsonb_array_length(data->'chunks')));
  ELSE
    RETURN false;
  END IF;
  RETURN true;
END;
$$;

REVOKE ALL ON FUNCTION evidence_ingestion_editor(text, text, uuid),
  evidence_require_ingestion_worker(text),
  evidence_ingestion_event(uuid, uuid), evidence_ingestion_job(job_runs),
  evidence_ingestion_end(job_runs, text, text, jsonb), evidence_ingestion_eligible(job_runs),
  evidence_claim_ingestion(text, text), evidence_step_ingestion(uuid, uuid, uuid, text, jsonb, text),
  evidence_enqueue_upload(text, text, uuid, uuid, uuid, uuid, jsonb, bytea, text),
  evidence_cancel_ingestion(text, text, uuid, uuid, text) FROM PUBLIC, :"runtime_role";
GRANT EXECUTE ON FUNCTION evidence_ingestion_job(job_runs),
  evidence_claim_ingestion(text, text), evidence_step_ingestion(uuid, uuid, uuid, text, jsonb, text),
  evidence_enqueue_upload(text, text, uuid, uuid, uuid, uuid, jsonb, bytea, text),
  evidence_cancel_ingestion(text, text, uuid, uuid, text) TO :"runtime_role";
