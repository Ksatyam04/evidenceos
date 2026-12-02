-- Apply after shared/core.sql and schema.sql. The runner supplies an owner-only
-- search path and the configured runtime role, inside the migration transaction.

CREATE FUNCTION evidence_active_membership()
RETURNS TABLE (user_id uuid, role text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path FROM CURRENT
AS $$
  SELECT m.user_id, m.role
  FROM auth_sessions AS s
  JOIN users AS u ON u.id = s.user_id
  JOIN memberships AS m ON m.user_id = s.user_id
  WHERE s.token_hash = NULLIF(current_setting('app.session_hash', true), '')::char(64)
    AND current_setting('app.session_hash', true) ~ '^[0-9a-f]{64}$'
    AND m.tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
    AND s.expires_at > statement_timestamp() AND s.revoked_at IS NULL
    AND u.disabled_at IS NULL AND m.active;
$$;
REVOKE ALL ON FUNCTION evidence_active_membership() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION evidence_active_membership() TO :"runtime_role";

CREATE FUNCTION evidence_bind_tenant(session_hash text, target_tenant uuid)
RETURNS TABLE (user_id uuid, role text)
LANGUAGE plpgsql SECURITY INVOKER
AS $$
BEGIN
  PERFORM set_config('app.session_hash', coalesce(session_hash, ''), true);
  PERFORM set_config('app.tenant_id', coalesce(target_tenant::text, ''), true);
  RETURN QUERY SELECT membership.user_id, membership.role
    FROM evidence_active_membership() AS membership;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'active tenant membership required' USING ERRCODE = '42501';
  END IF;
END;
$$;
ALTER FUNCTION evidence_bind_tenant(text, uuid) SET search_path FROM CURRENT;
REVOKE ALL ON FUNCTION evidence_bind_tenant(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION evidence_bind_tenant(text, uuid) TO :"runtime_role";

GRANT USAGE ON SCHEMA :"target_schema" TO :"runtime_role";
REVOKE ALL ON TABLE tenants, users, memberships, auth_sessions, preauth_csrf
  FROM PUBLIC, :"runtime_role";

-- Restrictive policies are ANDed with the core/domain tenant policies. Keep
-- the baseline policies and operator/maintenance path intact.
SELECT format(
  'REVOKE ALL ON TABLE %1$I FROM PUBLIC, %2$I;
   CREATE POLICY active_membership ON %1$I AS RESTRICTIVE TO %2$I USING
   ((SELECT EXISTS (SELECT 1 FROM evidence_active_membership())))',
  relation, :'runtime_role'
)
FROM unnest(ARRAY[
  'stored_files', 'job_runs', 'job_attempts', 'idempotency_records',
  'outbox_messages', 'tenant_events', 'audit_events', 'notifications',
  'evidence_collections', 'evidence_documents', 'evidence_document_versions',
  'evidence_sections', 'evidence_chunks', 'evidence_model_artifacts',
  'evidence_index_revisions', 'evidence_index_members', 'evidence_investigations',
  'evidence_query_runs', 'evidence_retrieval_hits', 'evidence_answers',
  'evidence_comparisons', 'evidence_tool_calls', 'evidence_note_proposals',
  'evidence_change_notes', 'evidence_feedback', 'evidence_evaluation_suites',
  'evidence_evaluation_items', 'evidence_evaluation_runs',
  'evidence_evaluation_exposures', 'evidence_cache_entries'
]) AS relation
\gexec

-- Grant the E02 data paths explicitly. Stateful operations (including review,
-- unseal, proposal confirmation and the worker) need their own vetted grants.
GRANT SELECT ON TABLE evidence_collections, evidence_documents,
  evidence_document_versions, evidence_sections, evidence_index_revisions,
  evidence_index_members, evidence_cache_entries, stored_files, job_runs,
  tenant_events, notifications TO :"runtime_role";

CREATE POLICY own_inbox ON notifications AS RESTRICTIVE FOR SELECT TO :"runtime_role"
  USING (user_id = (SELECT user_id FROM evidence_active_membership()));

GRANT INSERT (tenant_id, name, description, created_by) ON evidence_collections TO :"runtime_role";
GRANT UPDATE (name, description, source_policy, deleted_at)
  ON evidence_collections TO :"runtime_role";
GRANT INSERT (tenant_id, collection_id, title, source_kind) ON evidence_documents TO :"runtime_role";

CREATE POLICY collection_create_role ON evidence_collections AS RESTRICTIVE
  FOR INSERT TO :"runtime_role" WITH CHECK (
    created_by = (SELECT user_id FROM evidence_active_membership() WHERE role IN ('owner', 'editor'))
  );
CREATE POLICY collection_update_role ON evidence_collections AS RESTRICTIVE
  FOR UPDATE TO :"runtime_role" USING (
    (SELECT role FROM evidence_active_membership()) = 'owner'
  );
CREATE POLICY document_create_role ON evidence_documents AS RESTRICTIVE
  FOR INSERT TO :"runtime_role" WITH CHECK (
    source_kind = 'upload' AND (SELECT role FROM evidence_active_membership()) IN ('owner', 'editor')
  );
