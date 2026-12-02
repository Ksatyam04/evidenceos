-- This file runs through a direct connection using DATABASE_URL.
SELECT check_e02(
  current_user = session_user AND current_user = current_setting('app.test_runtime_role')
  AND NOT pg_has_role(current_user, current_setting('app.test_migration_role'), 'SET')
  AND NOT (SELECT rolsuper OR rolbypassrls OR rolcreaterole FROM pg_roles WHERE rolname = current_user)
  AND NOT has_schema_privilege(current_schema(), 'CREATE')
  AND NOT EXISTS (
    SELECT FROM pg_class
    WHERE relnamespace = current_schema()::regnamespace AND relowner = current_user::regrole
  ), 'runtime_identity');
SELECT check_e02(count(*) = 30, 'forced_rls_and_membership_policies')
FROM pg_policies p JOIN pg_class c ON c.relname = p.tablename
  AND c.relnamespace = current_schema()::regnamespace
WHERE p.schemaname = current_schema() AND p.policyname = 'active_membership'
  AND p.permissive = 'RESTRICTIVE' AND c.relrowsecurity AND c.relforcerowsecurity;
DO $$
DECLARE relation text;
BEGIN
  FOREACH relation IN ARRAY ARRAY['users','tenants','memberships','auth_sessions','preauth_csrf',
    'evidence_schema_migrations','evidence_note_proposals','evidence_evaluation_items',
    'evidence_evaluation_exposures'] LOOP
    PERFORM expect_e02(format('SELECT * FROM %I', relation), '42501', 'private_table_acl');
  END LOOP;
END $$;
\echo E02 passed runtime identity and grants

BEGIN;
SELECT check_e02((SELECT count(*) = 0 FROM evidence_collections), 'absent_context');
SELECT set_config('app.tenant_id', md5('tenant-a')::uuid::text, true);
SELECT check_e02((SELECT count(*) = 0 FROM evidence_collections), 'tenant_guc_only');
SELECT expect_e02(
  $$SELECT * FROM evidence_bind_tenant(repeat('9',64), md5('tenant-a')::uuid)$$, '42501', 'unknown_session');
SELECT expect_e02(
  $$SELECT * FROM evidence_bind_tenant(repeat('1',64) || 'a', md5('tenant-a')::uuid)$$, '42501', 'malformed_session');
SELECT expect_e02(
  $$SELECT * FROM evidence_bind_tenant(repeat('1',64), md5('tenant-b')::uuid)$$, '42501', 'foreign_membership');
\echo E02 passed missing and invalid authorization

DO $$
DECLARE relation text;
DECLARE side text;
DECLARE token text;
DECLARE isolated boolean;
BEGIN
  FOR side, token IN SELECT * FROM (VALUES ('a','3'), ('b','4')) AS inputs(side, token) LOOP
    PERFORM * FROM evidence_bind_tenant(repeat(token, 64), md5('tenant-' || side)::uuid);
    FOREACH relation IN ARRAY ARRAY['evidence_collections','evidence_documents','evidence_document_versions',
      'evidence_sections','stored_files','job_runs','tenant_events','evidence_index_revisions',
      'evidence_index_members','evidence_cache_entries'] LOOP
      EXECUTE format('SELECT count(*) = 1 AND bool_and(tenant_id = $1) FROM %I', relation)
         INTO isolated USING md5('tenant-' || side)::uuid;
      PERFORM check_e02(isolated, 'tenant_isolation_' || relation);
    END LOOP;
  END LOOP;
END $$;
\echo E02 passed two-tenant isolation

SELECT check_e02(user_id = md5('user-viewer')::uuid AND role = 'viewer', 'viewer_role')
FROM evidence_bind_tenant(repeat('3',64), md5('tenant-a')::uuid);
SELECT check_e02((SELECT count(*) = 0 FROM notifications), 'viewer_cannot_read_another_inbox');
SELECT expect_e02(
  $$INSERT INTO evidence_collections(tenant_id, name, created_by)
    VALUES (md5('tenant-a')::uuid, 'Viewer insert', md5('user-viewer')::uuid)$$,
  '42501', 'viewer_insert_denied');
SELECT expect_e02(
  $$INSERT INTO evidence_documents(tenant_id, collection_id, title, source_kind)
    VALUES (md5('tenant-a')::uuid, md5('collection-a')::uuid, 'Viewer document', 'upload')$$,
  '42501', 'viewer_document_denied');
WITH updated AS (UPDATE evidence_collections SET name = 'Viewer update' RETURNING id)
SELECT check_e02(count(*) = 0, 'viewer_update_denied') FROM updated;
SELECT expect_e02(
  $$DELETE FROM evidence_collections$$, '42501', 'viewer_delete_denied');
\echo E02 passed viewer denials

SELECT check_e02(user_id = md5('user-editor')::uuid AND role = 'editor', 'editor_role')
FROM evidence_bind_tenant(repeat('2',64), md5('tenant-a')::uuid);
INSERT INTO evidence_collections(tenant_id, name, created_by)
VALUES (md5('tenant-a')::uuid, 'Editor collection', md5('user-editor')::uuid);
SELECT check_e02((SELECT count(*) = 1 FROM evidence_collections WHERE name = 'Editor collection'),
  'editor_create_allowed');
INSERT INTO evidence_documents(tenant_id, collection_id, title, source_kind)
VALUES (md5('tenant-a')::uuid, md5('collection-a')::uuid, 'Editor document', 'upload');
SELECT check_e02((SELECT count(*) = 1 FROM evidence_documents WHERE title = 'Editor document'),
  'editor_document_allowed');
SELECT expect_e02(
  $$INSERT INTO evidence_collections(tenant_id, name, created_by)
    VALUES (md5('tenant-a')::uuid, 'Forged creator', md5('user-owner')::uuid)$$,
  '42501', 'editor_cannot_impersonate_creator');
SELECT expect_e02(
  $$INSERT INTO evidence_collections(tenant_id, name, created_by)
    VALUES (md5('tenant-b')::uuid, 'Foreign collection', md5('user-other')::uuid)$$,
  '42501', 'editor_cannot_write_foreign_tenant');
SELECT expect_e02(
  $$INSERT INTO evidence_documents(tenant_id, collection_id, title, source_kind)
    VALUES (md5('tenant-a')::uuid, md5('collection-b')::uuid, 'Foreign link', 'upload')$$,
  '23503', 'foreign_collection_composite_fk');
SELECT expect_e02(
  $$INSERT INTO evidence_documents(tenant_id, collection_id, title, source_kind)
    VALUES (md5('tenant-a')::uuid, md5('collection-a')::uuid, 'Remote import', 'official_url')$$,
  '42501', 'editor_cannot_register_remote_import');
WITH updated AS (UPDATE evidence_collections SET deleted_at = now() RETURNING id)
SELECT check_e02(count(*) = 0, 'editor_cannot_soft_delete_collection') FROM updated;
\echo E02 passed editor boundaries

SELECT check_e02(user_id = md5('user-owner')::uuid AND role = 'owner', 'owner_role')
FROM evidence_bind_tenant(repeat('1',64), md5('tenant-a')::uuid);
SELECT check_e02((SELECT count(*) = 1 FROM notifications), 'owner_can_read_own_inbox');
WITH updated AS (
  UPDATE evidence_collections SET description = 'Owner settings'
  WHERE id = md5('collection-a')::uuid RETURNING id
)
SELECT check_e02(count(*) = 1, 'owner_update_allowed') FROM updated;
SELECT expect_e02(
  $$UPDATE evidence_collections SET active_generator_id = md5('model-b')::uuid
    WHERE id = md5('collection-a')::uuid$$, '42501', 'model_activation_grant_absent');
SELECT expect_e02(
  $$UPDATE evidence_collections SET tenant_id = md5('tenant-b')::uuid$$,
  '42501', 'tenant_column_immutable_to_runtime');
WITH updated AS (
  UPDATE evidence_collections SET description = 'Foreign edit'
  WHERE id = md5('collection-b')::uuid RETURNING id
)
SELECT check_e02(count(*) = 0, 'owner_cannot_update_foreign_collection') FROM updated;
\echo E02 passed owner settings

DO $$
DECLARE token text;
BEGIN
  FOREACH token IN ARRAY ARRAY['5','6','7','8'] LOOP
    PERFORM expect_e02(
      format('SELECT * FROM evidence_bind_tenant(repeat(%L,64), md5(''tenant-a'')::uuid)', token),
      '42501', 'inactive_disabled_expired_or_revoked_' || token);
    PERFORM set_config('app.session_hash', repeat(token,64), true);
    PERFORM check_e02((SELECT count(*) = 0 FROM evidence_cache_entries), 'invalid_session_cache_denied');
  END LOOP;
END $$;
\echo E02 passed session and membership revocation

SELECT * FROM evidence_bind_tenant(repeat('1',64), md5('tenant-a')::uuid);
COMMIT;
SELECT check_e02(
  (SELECT count(*) = 0 FROM evidence_collections)
  AND nullif(current_setting('app.session_hash', true), '') IS NULL
  AND nullif(current_setting('app.tenant_id', true), '') IS NULL, 'commit_clears_context');
BEGIN;
SELECT * FROM evidence_bind_tenant(repeat('3',64), md5('tenant-a')::uuid);
ROLLBACK;
SELECT check_e02((SELECT count(*) = 0 FROM evidence_collections), 'rollback_clears_context');
\echo E02 passed transaction context reset
