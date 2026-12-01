-- EvidenceOS PostgreSQL 17 domain contract. Apply shared/core.sql first.
-- Migration owner creates objects; the runtime role must not own tables/BYPASSRLS.
-- Trusted request/worker transactions set app.tenant_id after active membership checks.
BEGIN;

CREATE TABLE evidence_collections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  description text NOT NULL DEFAULT '',
  source_policy jsonb NOT NULL DEFAULT '{"uploads":true,"remote":"postgresql_16_17_only"}',
  created_by uuid NOT NULL,
  deleted_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,created_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE evidence_documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  collection_id uuid NOT NULL,
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 240),
  source_kind text NOT NULL CHECK (source_kind IN ('upload','official_url')),
  canonical_url text,
  deleted_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,collection_id) REFERENCES evidence_collections(tenant_id,id)
);

CREATE TABLE evidence_document_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  document_id uuid NOT NULL,
  version_label text NOT NULL CHECK (length(version_label) BETWEEN 1 AND 80),
  sequence_no integer NOT NULL CHECK (sequence_no > 0),
  stored_file_id uuid NOT NULL,
  source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
  source_notice text NOT NULL,
  rights_declared_by uuid NOT NULL,
  retrieved_at timestamptz NOT NULL DEFAULT now(),
  parser_revision text NOT NULL,
  status text NOT NULL CHECK (status IN ('queued','parsing','ready','rejected','deleted')),
  validation jsonb NOT NULL DEFAULT '{}',
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,document_id,sequence_no),
  UNIQUE (tenant_id,document_id,version_label),
  FOREIGN KEY (tenant_id,document_id) REFERENCES evidence_documents(tenant_id,id),
  FOREIGN KEY (tenant_id,stored_file_id) REFERENCES stored_files(tenant_id,id),
  FOREIGN KEY (tenant_id,rights_declared_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE evidence_sections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  document_version_id uuid NOT NULL,
  ordinal integer NOT NULL CHECK (ordinal >= 0),
  anchor text NOT NULL,
  heading text NOT NULL,
  content text NOT NULL,
  source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,document_version_id,ordinal),
  FOREIGN KEY (tenant_id,document_version_id) REFERENCES evidence_document_versions(tenant_id,id)
);

CREATE TABLE evidence_chunks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  section_id uuid NOT NULL,
  ordinal integer NOT NULL CHECK (ordinal >= 0),
  content text NOT NULL,
  token_count integer NOT NULL CHECK (token_count > 0),
  chunker_revision text NOT NULL,
  tokenizer_revision text NOT NULL,
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,section_id,chunker_revision,ordinal),
  FOREIGN KEY (tenant_id,section_id) REFERENCES evidence_sections(tenant_id,id)
);

CREATE TABLE evidence_model_artifacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  kind text NOT NULL CHECK (kind IN ('embedding','generator','reranker')),
  name text NOT NULL,
  revision text NOT NULL,
  file_sha256 text NOT NULL CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
  tokenizer_revision text NOT NULL,
  chat_template_revision text,
  runtime_revision text NOT NULL,
  quantization text,
  source_url text NOT NULL,
  license_notice text NOT NULL,
  trial jsonb NOT NULL DEFAULT '{}',
  status text NOT NULL CHECK (status IN ('registered','trial_passed','trial_failed','disabled')),
  UNIQUE (tenant_id,id)
);
ALTER TABLE evidence_collections ADD COLUMN active_generator_id uuid;
ALTER TABLE evidence_collections ADD CONSTRAINT evidence_collection_generator_fk
  FOREIGN KEY (tenant_id,active_generator_id) REFERENCES evidence_model_artifacts(tenant_id,id);

CREATE TABLE evidence_index_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  collection_id uuid NOT NULL,
  embedding_model_id uuid NOT NULL,
  corpus_sha256 text NOT NULL CHECK (corpus_sha256 ~ '^[0-9a-f]{64}$'),
  manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
  artifact_file_id uuid NOT NULL,
  configuration jsonb NOT NULL,
  state text NOT NULL CHECK (state IN ('building','ready','active','superseded','failed','deleted')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,collection_id,id),
  FOREIGN KEY (tenant_id,collection_id) REFERENCES evidence_collections(tenant_id,id),
  FOREIGN KEY (tenant_id,embedding_model_id) REFERENCES evidence_model_artifacts(tenant_id,id),
  FOREIGN KEY (tenant_id,artifact_file_id) REFERENCES stored_files(tenant_id,id)
);
CREATE UNIQUE INDEX evidence_one_active_index
  ON evidence_index_revisions(tenant_id,collection_id) WHERE state='active';

CREATE TABLE evidence_index_members (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  index_revision_id uuid NOT NULL,
  document_version_id uuid NOT NULL,
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,index_revision_id,document_version_id),
  FOREIGN KEY (tenant_id,index_revision_id) REFERENCES evidence_index_revisions(tenant_id,id),
  FOREIGN KEY (tenant_id,document_version_id) REFERENCES evidence_document_versions(tenant_id,id)
);

CREATE TABLE evidence_investigations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  collection_id uuid NOT NULL,
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 240),
  created_by uuid NOT NULL,
  revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
  archived_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,collection_id,id),
  FOREIGN KEY (tenant_id,collection_id) REFERENCES evidence_collections(tenant_id,id),
  FOREIGN KEY (tenant_id,created_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE evidence_query_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  collection_id uuid NOT NULL,
  investigation_id uuid NOT NULL,
  index_revision_id uuid NOT NULL,
  job_id uuid NOT NULL,
  generator_model_id uuid,
  requested_by uuid NOT NULL,
  question text NOT NULL CHECK (length(question) BETWEEN 1 AND 2000),
  scope jsonb NOT NULL,
  configuration jsonb NOT NULL,
  mode text NOT NULL CHECK (mode IN ('retrieval','generation')),
  prompt_revision text,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,collection_id,investigation_id)
    REFERENCES evidence_investigations(tenant_id,collection_id,id),
  FOREIGN KEY (tenant_id,collection_id,index_revision_id)
    REFERENCES evidence_index_revisions(tenant_id,collection_id,id),
  FOREIGN KEY (tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
  FOREIGN KEY (tenant_id,generator_model_id) REFERENCES evidence_model_artifacts(tenant_id,id),
  FOREIGN KEY (tenant_id,requested_by) REFERENCES memberships(tenant_id,user_id),
  CHECK (mode <> 'generation' OR generator_model_id IS NOT NULL)
);

CREATE TABLE evidence_retrieval_hits (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  query_run_id uuid NOT NULL,
  chunk_id uuid NOT NULL,
  rank integer NOT NULL CHECK (rank > 0),
  score double precision NOT NULL,
  retriever text NOT NULL CHECK (retriever IN ('bm25','dense','rrf')),
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,query_run_id,retriever,rank),
  FOREIGN KEY (tenant_id,query_run_id) REFERENCES evidence_query_runs(tenant_id,id),
  FOREIGN KEY (tenant_id,chunk_id) REFERENCES evidence_chunks(tenant_id,id)
);

CREATE TABLE evidence_answers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  query_run_id uuid NOT NULL,
  disposition text NOT NULL CHECK (disposition IN ('answered','abstained','failed')),
  claims jsonb NOT NULL,
  validation jsonb NOT NULL,
  metrics jsonb NOT NULL DEFAULT '{}',
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,query_run_id),
  FOREIGN KEY (tenant_id,query_run_id) REFERENCES evidence_query_runs(tenant_id,id)
);

CREATE TABLE evidence_comparisons (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  investigation_id uuid NOT NULL,
  from_version_id uuid NOT NULL,
  to_version_id uuid NOT NULL,
  job_id uuid NOT NULL,
  report jsonb NOT NULL DEFAULT '{}',
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,investigation_id) REFERENCES evidence_investigations(tenant_id,id),
  FOREIGN KEY (tenant_id,from_version_id) REFERENCES evidence_document_versions(tenant_id,id),
  FOREIGN KEY (tenant_id,to_version_id) REFERENCES evidence_document_versions(tenant_id,id),
  FOREIGN KEY (tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
  CHECK (from_version_id <> to_version_id)
);

CREATE TABLE evidence_tool_calls (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  query_run_id uuid NOT NULL,
  ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 3),
  tool text NOT NULL CHECK (tool IN ('search_sections','fetch_section','compare_versions','propose_change_note')),
  arguments jsonb NOT NULL,
  decision text NOT NULL CHECK (decision IN ('allowed','rejected','awaiting_confirmation')),
  outcome jsonb NOT NULL,
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,query_run_id,ordinal),
  FOREIGN KEY (tenant_id,query_run_id) REFERENCES evidence_query_runs(tenant_id,id)
);

CREATE TABLE evidence_note_proposals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  query_run_id uuid NOT NULL,
  requested_by uuid NOT NULL,
  canonical_payload text NOT NULL CHECK (octet_length(canonical_payload) <= 65536),
  content_sha256 text NOT NULL,
  signing_key_version text NOT NULL CHECK (signing_key_version ~ '^[A-Za-z0-9_-]{1,32}$'),
  token_sha256 text NOT NULL CHECK (token_sha256 ~ '^[0-9a-f]{64}$'),
  expires_at timestamptz NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','confirmed','expired','rejected')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,id,content_sha256),
  CHECK (jsonb_typeof(canonical_payload::jsonb) = 'object'),
  CHECK (content_sha256 = encode(sha256(convert_to(canonical_payload,'UTF8')),'hex')),
  CHECK (expires_at > created_at),
  CHECK (date_trunc('second',expires_at) = expires_at),
  FOREIGN KEY (tenant_id,query_run_id) REFERENCES evidence_query_runs(tenant_id,id),
  FOREIGN KEY (tenant_id,requested_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE evidence_change_notes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  proposal_id uuid NOT NULL,
  confirmed_by uuid NOT NULL,
  canonical_payload text NOT NULL,
  content_sha256 text NOT NULL,
  status text NOT NULL DEFAULT 'draft' CHECK (status='draft'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,proposal_id),
  CHECK (content_sha256 = encode(sha256(convert_to(canonical_payload,'UTF8')),'hex')),
  FOREIGN KEY (tenant_id,proposal_id,content_sha256)
    REFERENCES evidence_note_proposals(tenant_id,id,content_sha256),
  FOREIGN KEY (tenant_id,confirmed_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE evidence_feedback (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  query_run_id uuid NOT NULL,
  created_by uuid NOT NULL,
  rating text NOT NULL CHECK (rating IN ('supported','unsupported','wrong_version','missing_evidence','unsafe')),
  comment text NOT NULL DEFAULT '' CHECK (length(comment) <= 4000),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,query_run_id) REFERENCES evidence_query_runs(tenant_id,id),
  FOREIGN KEY (tenant_id,created_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE evidence_evaluation_suites (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  collection_id uuid NOT NULL,
  name text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('gold','adversarial')),
  status text NOT NULL CHECK (status IN ('draft','frozen','consumed')),
  manifest_sha256 text,
  frozen_at timestamptz,
  final_unsealed_at timestamptz,
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,collection_id) REFERENCES evidence_collections(tenant_id,id)
);

CREATE TABLE evidence_evaluation_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  suite_id uuid NOT NULL,
  family_id text NOT NULL,
  split text NOT NULL CHECK (split IN ('development','final','historical','adversarial')),
  question text NOT NULL,
  labels jsonb NOT NULL,
  reviewed_by uuid,
  reviewed_at timestamptz,
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,suite_id) REFERENCES evidence_evaluation_suites(tenant_id,id),
  FOREIGN KEY (tenant_id,reviewed_by) REFERENCES memberships(tenant_id,user_id),
  CHECK ((reviewed_by IS NULL) = (reviewed_at IS NULL))
);

CREATE TABLE evidence_evaluation_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  suite_id uuid NOT NULL,
  job_id uuid NOT NULL,
  phase text NOT NULL CHECK (phase IN ('development','final','exploratory','adversarial')),
  execution_mode text NOT NULL CHECK (execution_mode IN ('fixture','real_model','retrieval')),
  configuration jsonb NOT NULL,
  configuration_sha256 text NOT NULL CHECK (configuration_sha256 ~ '^[0-9a-f]{64}$'),
  results jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,suite_id) REFERENCES evidence_evaluation_suites(tenant_id,id),
  FOREIGN KEY (tenant_id,job_id) REFERENCES job_runs(tenant_id,id)
);
CREATE UNIQUE INDEX evidence_one_final_run
  ON evidence_evaluation_runs(tenant_id,suite_id) WHERE phase='final';

-- Family identities survive suite clones, paraphrase aliases and corpus versions.
CREATE TABLE evidence_evaluation_exposures (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  source_family_key text NOT NULL CHECK (length(source_family_key) BETWEEN 1 AND 300),
  canonical_group_sha256 char(64) NOT NULL CHECK (canonical_group_sha256 ~ '^[0-9a-f]{64}$'),
  exposure_kind text NOT NULL CHECK (exposure_kind IN ('development','inspection','final')),
  job_id uuid,
  recorded_by uuid NOT NULL,
  evaluation_bundle_sha256 char(64),
  provenance jsonb NOT NULL CHECK (jsonb_typeof(provenance)='object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id,id),
  FOREIGN KEY (tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
  FOREIGN KEY (tenant_id,recorded_by) REFERENCES memberships(tenant_id,user_id),
  CHECK (exposure_kind='inspection' OR job_id IS NOT NULL),
  CHECK ((exposure_kind='final') = (evaluation_bundle_sha256 IS NOT NULL)),
  CHECK (evaluation_bundle_sha256 IS NULL OR evaluation_bundle_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE UNIQUE INDEX evidence_one_final_group
  ON evidence_evaluation_exposures(tenant_id,source_family_key,canonical_group_sha256)
  WHERE exposure_kind='final';
CREATE INDEX evidence_exposure_lookup
  ON evidence_evaluation_exposures(tenant_id,source_family_key,canonical_group_sha256,exposure_kind);
CREATE FUNCTION evidence_reject_exposure_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'evaluation exposure history is immutable' USING ERRCODE='23514';
END $$;
CREATE TRIGGER evidence_exposure_immutable BEFORE UPDATE OR DELETE ON evidence_evaluation_exposures
  FOR EACH ROW EXECUTE FUNCTION evidence_reject_exposure_change();

CREATE TABLE evidence_cache_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  collection_id uuid NOT NULL,
  key_sha256 text NOT NULL CHECK (key_sha256 ~ '^[0-9a-f]{64}$'),
  provenance jsonb NOT NULL,
  artifact_file_id uuid NOT NULL,
  expires_at timestamptz NOT NULL,
  UNIQUE (tenant_id,id),
  UNIQUE (tenant_id,collection_id,key_sha256),
  FOREIGN KEY (tenant_id,collection_id) REFERENCES evidence_collections(tenant_id,id),
  FOREIGN KEY (tenant_id,artifact_file_id) REFERENCES stored_files(tenant_id,id)
);

-- Use core idempotency_records: (tenant_id,principal_id,operation,key),
-- request_hash,response_status,response_body,expires_at. Commit it atomically
-- with the domain result and job/audit/outbox; never create a second registry.
-- Core audit/events/jobs/files remain the shared contract. No domain cascade
-- silently deletes source history; an authorized deletion job redacts artifacts.
-- Application services additionally validate collection membership of index
-- members/hits/comparisons/JSON citations, active roles, immutable/frozen rows,
-- proposal expiry/token ownership and authorization changes before every read.
-- Confirmation tokens are rederived by trusted code using the stored key version,
-- fixed expiry, proposal/tenant/actor and exact content hash; never recover a random
-- secret from token_sha256. Retain old keys until pending proposals expire or are
-- explicitly invalidated. No raw token/key enters a model response or telemetry.
-- Evaluation reservations serialize canonical family-group keys, check prior
-- development/inspection/final exposure across suites, and commit the whole frozen
-- bundle plus final rows with its job. Only the same job/bundle may resume. Aliases
-- cannot mint fresh families; external exposure still needs honest declaration.
DO $$
DECLARE domain_table text;
BEGIN
  FOREACH domain_table IN ARRAY ARRAY[
    'evidence_collections','evidence_documents','evidence_document_versions',
    'evidence_sections','evidence_chunks','evidence_model_artifacts',
    'evidence_index_revisions','evidence_index_members','evidence_investigations',
    'evidence_query_runs','evidence_retrieval_hits','evidence_answers',
    'evidence_comparisons','evidence_tool_calls','evidence_note_proposals',
    'evidence_change_notes','evidence_feedback','evidence_evaluation_suites',
    'evidence_evaluation_items','evidence_evaluation_runs','evidence_evaluation_exposures',
    'evidence_cache_entries'
  ] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', domain_table);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', domain_table);
    EXECUTE format(
      'CREATE POLICY tenant_scope ON %I USING (tenant_id = nullif(current_setting(''app.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id = nullif(current_setting(''app.tenant_id'',true),'''')::uuid)',
      domain_table
    );
  END LOOP;
END $$;
COMMIT;
