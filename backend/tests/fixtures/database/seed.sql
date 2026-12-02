-- All identities, sources and artifacts below are synthetic. Seed the original
-- schema first so the authorization migration also exercises existing rows.
BEGIN;
INSERT INTO tenants (id, name)
SELECT md5('tenant-' || side)::uuid, 'Synthetic tenant ' || side
FROM unnest(ARRAY['a','b']) AS side;

INSERT INTO users (id, email, password_hash, disabled_at)
SELECT md5('user-' || actor)::uuid, actor || '@example.invalid', 'unused synthetic login',
       CASE WHEN actor = 'disabled' THEN now() END
FROM unnest(ARRAY['owner','editor','viewer','other','inactive','disabled']) AS actor;

INSERT INTO memberships (tenant_id, user_id, role, active)
SELECT md5(CASE WHEN actor = 'other' THEN 'tenant-b' ELSE 'tenant-a' END)::uuid,
       md5('user-' || actor)::uuid,
       CASE WHEN actor IN ('owner','editor') THEN actor ELSE 'viewer' END,
       actor <> 'inactive'
FROM unnest(ARRAY['owner','editor','viewer','other','inactive','disabled']) AS actor;

INSERT INTO auth_sessions (token_hash, user_id, csrf_hash, expires_at, revoked_at)
SELECT repeat(token, 64), md5('user-' || actor)::uuid, repeat('0', 64),
       now() + CASE WHEN token = '7' THEN interval '-1 hour' ELSE interval '1 hour' END,
       CASE WHEN token = '8' THEN now() END
FROM (VALUES ('1','owner'), ('2','editor'), ('3','viewer'), ('4','other'),
             ('5','inactive'), ('6','disabled'), ('7','owner'), ('8','owner')) AS sessions(token, actor);

DO $$
DECLARE
  side text;
  tenant uuid;
  actor uuid;
  collection uuid;
  document uuid;
  version uuid;
  file uuid;
  model uuid;
  idx uuid;
BEGIN
  FOREACH side IN ARRAY ARRAY['a','b'] LOOP
    tenant := md5('tenant-' || side)::uuid;
    actor := md5(CASE WHEN side = 'a' THEN 'user-owner' ELSE 'user-other' END)::uuid;
    collection := md5('collection-' || side)::uuid;
    document := md5('document-' || side)::uuid;
    version := md5('version-' || side)::uuid;
    file := md5('file-' || side)::uuid;
    model := md5('model-' || side)::uuid;
    idx := md5('index-' || side)::uuid;
    PERFORM set_config('app.tenant_id', tenant::text, true);

    INSERT INTO stored_files (id, tenant_id, storage_key, sha256, mime_type, size_bytes, status, created_by)
    VALUES (file, tenant, 'synthetic-' || side, repeat('a', 64), 'text/plain', 12, 'available', actor);
    INSERT INTO job_runs (id, tenant_id, kind, requested_by)
    VALUES (md5('job-' || side)::uuid, tenant, 'synthetic', actor);
    INSERT INTO tenant_events (tenant_id, topic, payload)
    VALUES (tenant, 'synthetic', '{}');
    INSERT INTO notifications (tenant_id, user_id, topic, resource_kind)
    VALUES (tenant, actor, 'synthetic', 'collection');

    INSERT INTO evidence_collections (id, tenant_id, name, created_by)
    VALUES (collection, tenant, 'Synthetic collection ' || side, actor);
    INSERT INTO evidence_documents (id, tenant_id, collection_id, title, source_kind)
    VALUES (document, tenant, collection, 'Synthetic document ' || side, 'upload');
    INSERT INTO evidence_document_versions
      (id, tenant_id, document_id, version_label, sequence_no, stored_file_id, source_sha256,
       source_notice, rights_declared_by, parser_revision, status)
    VALUES (version, tenant, document, 'v1', 1, file, repeat('a', 64), 'Synthetic', actor, 'fixture', 'ready');
    INSERT INTO evidence_sections
      (tenant_id, document_version_id, ordinal, anchor, heading, content, source_sha256)
    VALUES (tenant, version, 0, 'example', 'Synthetic section', 'Example text', repeat('a', 64));
    INSERT INTO evidence_model_artifacts
      (id, tenant_id, kind, name, revision, file_sha256, tokenizer_revision, runtime_revision,
       source_url, license_notice, status)
    VALUES (model, tenant, 'embedding', 'Synthetic model', 'fixture', repeat('b', 64),
            'fixture', 'fixture', 'https://example.invalid/model', 'Synthetic', 'registered');
    INSERT INTO evidence_index_revisions
      (id, tenant_id, collection_id, embedding_model_id, corpus_sha256, manifest_sha256,
       artifact_file_id, configuration, state)
    VALUES (idx, tenant, collection, model, repeat('c', 64), repeat('d', 64), file, '{}', 'active');
    INSERT INTO evidence_index_members (tenant_id, index_revision_id, document_version_id)
    VALUES (tenant, idx, version);
    INSERT INTO evidence_cache_entries
      (tenant_id, collection_id, key_sha256, provenance, artifact_file_id, expires_at)
    VALUES (tenant, collection, repeat('e', 64), '{}', file, now() + interval '1 hour');
  END LOOP;
END $$;
COMMIT;

-- The test-only assertions run with the invoking role's permissions.
CREATE FUNCTION check_e02(passed boolean, label text)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER AS $$
BEGIN
  IF passed IS DISTINCT FROM true THEN
    RAISE EXCEPTION 'E02 assertion: %', label;
  END IF;
END;
$$;

CREATE FUNCTION expect_e02(statement text, expected_code text, label text)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER AS $$
BEGIN
  BEGIN
    EXECUTE statement;
  EXCEPTION WHEN OTHERS THEN
    PERFORM check_e02(SQLSTATE = expected_code, label);
    RETURN;
  END;
  PERFORM check_e02(false, label);
END;
$$;
REVOKE ALL ON FUNCTION check_e02(boolean, text), expect_e02(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION check_e02(boolean, text), expect_e02(text, text, text) TO :"runtime_role";
