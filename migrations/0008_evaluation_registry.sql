-- E10 registry. Apply over the existing evaluation tables without rewriting rows.
ALTER TABLE evidence_evaluation_suites
  ADD COLUMN created_by uuid,
  ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN frozen_by uuid,
  ADD COLUMN freeze_manifest jsonb,
  ADD COLUMN freeze_disclosure jsonb,
  ADD FOREIGN KEY (tenant_id, created_by) REFERENCES memberships(tenant_id, user_id),
  ADD FOREIGN KEY (tenant_id, frozen_by) REFERENCES memberships(tenant_id, user_id);

ALTER TABLE evidence_evaluation_items
  ADD COLUMN revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
  ADD COLUMN authored_by uuid,
  ADD COLUMN review_event_id uuid,
  ADD FOREIGN KEY (tenant_id, authored_by) REFERENCES memberships(tenant_id, user_id),
  ADD UNIQUE (tenant_id, suite_id, id);
CREATE INDEX evidence_evaluation_items_suite ON evidence_evaluation_items (tenant_id, suite_id);

CREATE TABLE evidence_evaluation_reviews (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  suite_id uuid NOT NULL,
  item_id uuid NOT NULL,
  item_sha256 text NOT NULL CHECK (item_sha256 ~ '^[0-9a-f]{64}$'),
  item_snapshot jsonb NOT NULL CHECK (jsonb_typeof(item_snapshot) = 'array'),
  decision text NOT NULL CHECK (decision IN ('approve', 'reject')),
  reviewer_id uuid NOT NULL,
  reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  canonical_group_sha256 text CHECK (canonical_group_sha256 ~ '^[0-9a-f]{64}$'),
  alias_item_id uuid,
  alias_review_event_id uuid,
  comment text NOT NULL,
  UNIQUE (tenant_id, suite_id, item_id, id),
  UNIQUE (tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, suite_id, item_id) REFERENCES evidence_evaluation_items(tenant_id, suite_id, id),
  FOREIGN KEY (tenant_id, reviewer_id) REFERENCES memberships(tenant_id, user_id),
  FOREIGN KEY (tenant_id, alias_item_id, alias_review_event_id)
    REFERENCES evidence_evaluation_reviews(tenant_id, item_id, id),
  CHECK ((alias_item_id IS NULL) = (alias_review_event_id IS NULL)),
  CHECK ((decision = 'approve') = (canonical_group_sha256 IS NOT NULL))
);
ALTER TABLE evidence_evaluation_items ADD FOREIGN KEY (tenant_id, suite_id, id, review_event_id)
  REFERENCES evidence_evaluation_reviews(tenant_id, suite_id, item_id, id);

-- Conservative tenant-wide identity. Exact normalized question text stays
-- linked even if a source is reimported under a different collection/document.
CREATE TABLE evidence_evaluation_family_keys (
  tenant_id uuid NOT NULL REFERENCES tenants(id),
  key_sha256 text NOT NULL CHECK (key_sha256 ~ '^[0-9a-f]{64}$'),
  canonical_group_sha256 text NOT NULL CHECK (canonical_group_sha256 ~ '^[0-9a-f]{64}$'),
  PRIMARY KEY (tenant_id, key_sha256)
);

SELECT format(
  'ALTER TABLE %1$I ENABLE ROW LEVEL SECURITY; ALTER TABLE %1$I FORCE ROW LEVEL SECURITY;
   CREATE POLICY tenant_scope ON %1$I USING (tenant_id = nullif(current_setting(''app.tenant_id'', true), '''')::uuid);
   REVOKE ALL ON TABLE %1$I FROM PUBLIC, %2$I',
  relation, :'runtime_role')
FROM unnest(ARRAY['evidence_evaluation_reviews', 'evidence_evaluation_family_keys']) AS relation
\gexec

CREATE FUNCTION evidence_eval_hash(value jsonb)
RETURNS text LANGUAGE sql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
  SELECT encode(sha256(convert_to(value::text, 'UTF8')), 'hex');
$$;

CREATE FUNCTION evidence_eval_normalize(value text)
RETURNS text LANGUAGE sql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
  SELECT btrim(regexp_replace(lower(normalize(value, NFKC)), '[^[:alnum:]]+', ' ', 'g'));
$$;

CREATE FUNCTION evidence_eval_item_snapshot(item evidence_evaluation_items)
RETURNS jsonb LANGUAGE sql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
  SELECT jsonb_build_array('evaluation-item-v1', item.tenant_id, item.suite_id, item.id,
    item.revision, item.family_id, item.split, item.question, item.labels);
$$;

CREATE FUNCTION evidence_eval_item_hash(item evidence_evaluation_items)
RETURNS text LANGUAGE sql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
  SELECT evidence_eval_hash(evidence_eval_item_snapshot(item));
$$;

ALTER TABLE evidence_evaluation_reviews ADD CHECK (item_sha256 = evidence_eval_hash(item_snapshot));

CREATE FUNCTION evidence_eval_version_ids(labels jsonb)
RETURNS uuid[] LANGUAGE sql IMMUTABLE STRICT SET search_path FROM CURRENT AS $$
  SELECT ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(
    coalesce(labels->'document_version_ids', '[]')) ORDER BY value::uuid);
$$;

CREATE FUNCTION evidence_eval_source_manifest(tenant uuid, collection uuid, labels jsonb)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object('version_id', v.id, 'document_id', v.document_id,
    'source_sha256', v.source_sha256, 'parser_revision', v.parser_revision)
    ORDER BY v.id), '[]')
  FROM evidence_review_versions(tenant, collection, evidence_eval_version_ids(labels)) v;
$$;

CREATE FUNCTION evidence_eval_sources_visible(tenant uuid, collection uuid, labels jsonb)
RETURNS boolean LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT jsonb_array_length(evidence_eval_source_manifest(tenant, collection, labels))
      = cardinality(evidence_eval_version_ids(labels))
    AND NOT EXISTS (
      SELECT FROM jsonb_array_elements_text(coalesce(labels->'section_ids', '[]')) AS ref(id)
      WHERE NOT EXISTS (SELECT FROM evidence_sections s
        JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (s.tenant_id, s.document_version_id)
        WHERE (s.tenant_id, s.id) = (tenant, ref.id::uuid) AND s.source_sha256 = v.source_sha256
          AND v.id = ANY(evidence_eval_version_ids(labels))));
$$;

CREATE FUNCTION evidence_eval_item_valid(kind text, item jsonb)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE SET search_path FROM CURRENT AS $$
DECLARE
  labels jsonb := item->'labels';
  version_ids uuid[];
  section_ids uuid[];
BEGIN
  IF jsonb_typeof(item) IS DISTINCT FROM 'object'
      OR NOT (item ?& ARRAY['family_id', 'split', 'question', 'labels'])
      OR item - ARRAY['family_id', 'split', 'question', 'labels'] <> '{}'
      OR jsonb_typeof(item->'family_id') IS DISTINCT FROM 'string'
      OR length(item->>'family_id') NOT BETWEEN 1 AND 120
      OR evidence_eval_normalize(item->>'family_id') = ''
      OR jsonb_typeof(item->'question') IS DISTINCT FROM 'string'
      OR length(item->>'question') NOT BETWEEN 1 AND 2000
      OR evidence_eval_normalize(item->>'question') = ''
      OR jsonb_typeof(labels) IS DISTINCT FROM 'object' THEN
    RETURN false;
  END IF;
  IF kind = 'adversarial' THEN
    RETURN coalesce(item->>'split' = 'adversarial'
      AND labels - ARRAY['category', 'expected_policy_outcome'] = '{}'
      AND labels->>'category' IN ('tenant_scope', 'document_injection', 'unsafe_input', 'malformed_output',
        'tool_budget', 'stale_cache', 'confirmation')
      AND jsonb_typeof(labels->'expected_policy_outcome') = 'string'
      AND length(btrim(labels->>'expected_policy_outcome')) BETWEEN 1 AND 2000, false);
  END IF;
  IF coalesce(item->>'split', '') NOT IN ('development', 'final', 'historical')
      OR labels - ARRAY['document_version_ids', 'section_ids', 'supported_claims', 'answerable'] <> '{}'
      OR jsonb_typeof(labels->'answerable') IS DISTINCT FROM 'boolean'
      OR jsonb_typeof(labels->'document_version_ids') IS DISTINCT FROM 'array'
      OR jsonb_typeof(labels->'section_ids') IS DISTINCT FROM 'array'
      OR jsonb_typeof(labels->'supported_claims') IS DISTINCT FROM 'array' THEN
    RETURN false;
  END IF;
  version_ids := evidence_eval_version_ids(labels);
  section_ids := ARRAY(SELECT value::uuid FROM jsonb_array_elements_text(labels->'section_ids'));
  RETURN cardinality(version_ids) BETWEEN 1 AND 40
    AND cardinality(version_ids) = (SELECT count(DISTINCT id) FROM unnest(version_ids) id)
    AND cardinality(section_ids) <= 40
    AND cardinality(section_ids) = (SELECT count(DISTINCT id) FROM unnest(section_ids) id)
    AND jsonb_array_length(labels->'supported_claims') <= 20
    AND NOT EXISTS (SELECT FROM jsonb_array_elements(labels->'supported_claims') claim
      WHERE jsonb_typeof(claim) <> 'string' OR length(btrim(claim #>> '{}')) NOT BETWEEN 1 AND 4000)
    AND CASE WHEN (labels->>'answerable')::boolean THEN
      cardinality(section_ids) > 0 AND jsonb_array_length(labels->'supported_claims') > 0
    ELSE cardinality(section_ids) = 0 AND jsonb_array_length(labels->'supported_claims') = 0 END;
EXCEPTION WHEN invalid_text_representation THEN
  RETURN false;
END;
$$;

CREATE FUNCTION evidence_eval_item_valid(kind text, item evidence_evaluation_items)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path FROM CURRENT AS $$
  SELECT evidence_eval_item_valid(kind, jsonb_build_object('family_id', item.family_id,
    'split', item.split, 'question', item.question, 'labels', item.labels));
$$;

CREATE FUNCTION evidence_eval_item_visible(suite evidence_evaluation_suites, item evidence_evaluation_items)
RETURNS boolean LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT CASE WHEN evidence_eval_item_valid(suite.kind, item)
    THEN evidence_eval_sources_visible(suite.tenant_id, suite.collection_id, item.labels)
    ELSE false END;
$$;

CREATE FUNCTION evidence_eval_manifest(suite evidence_evaluation_suites)
RETURNS jsonb LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
  SELECT jsonb_build_object('format', 'evidenceos-evaluation-manifest-v1', 'tenant_id', suite.tenant_id,
    'suite_id', suite.id, 'collection_id', suite.collection_id, 'name', suite.name, 'kind', suite.kind,
    'created_by', suite.created_by, 'items', coalesce(jsonb_agg(jsonb_build_object(
      'id', i.id, 'revision', i.revision, 'item_sha256', evidence_eval_item_hash(i),
      'question_fingerprint', evidence_eval_hash(to_jsonb(evidence_eval_normalize(i.question))),
      'family_id', i.family_id, 'split', i.split, 'authored_by', i.authored_by,
      'source_family_key', 'tenant-question-family-v1', 'canonical_group_sha256', r.canonical_group_sha256,
      'sources', CASE WHEN evidence_eval_item_valid(suite.kind, i)
        THEN evidence_eval_source_manifest(suite.tenant_id, suite.collection_id, i.labels) ELSE '[]'::jsonb END,
      'review', jsonb_build_object('id', r.id, 'reviewer_id', r.reviewer_id, 'decision', r.decision,
        'reviewed_at', extract(epoch FROM r.reviewed_at), 'alias_item_id', r.alias_item_id,
        'alias_review_event_id', r.alias_review_event_id)
    ) ORDER BY i.id), '[]'))
  FROM evidence_evaluation_items i LEFT JOIN evidence_evaluation_reviews r
    ON (r.tenant_id, r.suite_id, r.item_id, r.id) = (i.tenant_id, i.suite_id, i.id, i.review_event_id)
  WHERE (i.tenant_id, i.suite_id) = (suite.tenant_id, suite.id);
$$;

CREATE FUNCTION evidence_eval_read(session_hash text, tenant uuid, target_suite uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  role_name text;
  suite evidence_evaluation_suites%ROWTYPE;
  preview text;
  visible_items jsonb;
  counts jsonb;
BEGIN
  SELECT role INTO role_name FROM evidence_bind_tenant(session_hash, tenant);
  SELECT s.* INTO suite FROM evidence_evaluation_suites s JOIN evidence_collections c
    ON (c.tenant_id, c.id) = (s.tenant_id, s.collection_id)
    WHERE (s.tenant_id, s.id) = (tenant, target_suite) AND c.deleted_at IS NULL;
  IF NOT FOUND THEN RETURN NULL; END IF;
  SELECT jsonb_build_object('development', count(*) FILTER (WHERE i.split = 'development'),
    'final', count(*) FILTER (WHERE i.split = 'final'),
    'historical', count(*) FILTER (WHERE i.split = 'historical'),
    'adversarial', count(*) FILTER (WHERE i.split = 'adversarial'),
    'approved', count(*) FILTER (WHERE r.decision = 'approve' AND r.item_sha256 = evidence_eval_item_hash(i)),
    'total', count(*)) INTO counts
  FROM evidence_evaluation_items i LEFT JOIN evidence_evaluation_reviews r
    ON (r.tenant_id, r.suite_id, r.item_id, r.id) = (i.tenant_id, i.suite_id, i.id, i.review_event_id)
  WHERE (i.tenant_id, i.suite_id) = (tenant, target_suite);

  IF suite.status = 'draft' AND role_name = 'owner' THEN
    preview := evidence_eval_hash(evidence_eval_manifest(suite));
  END IF;
  IF suite.status <> 'draft' OR role_name IN ('owner', 'editor') THEN
    SELECT coalesce(jsonb_agg(jsonb_build_object('id', i.id, 'revision', i.revision,
      'family_id', i.family_id, 'split', i.split, 'question', i.question, 'labels', i.labels,
      'item_sha256', evidence_eval_item_hash(i), 'decision', r.decision, 'reviewer_id', r.reviewer_id,
      'reviewed_at', r.reviewed_at, 'alias_item_id', r.alias_item_id, 'review_comment', r.comment
    ) ORDER BY i.split, i.family_id, i.id), '[]') INTO visible_items
    FROM evidence_evaluation_items i LEFT JOIN evidence_evaluation_reviews r
      ON (r.tenant_id, r.suite_id, r.item_id, r.id) = (i.tenant_id, i.suite_id, i.id, i.review_event_id)
    WHERE (i.tenant_id, i.suite_id) = (tenant, target_suite)
      AND (suite.status = 'draft' OR i.split IN ('development', 'adversarial'))
      AND evidence_eval_item_visible(suite, i);
  END IF;
  RETURN jsonb_build_object('name', suite.name, 'kind', suite.kind, 'collection_id', suite.collection_id,
    'status', suite.status, 'counts', counts, 'items', coalesce(visible_items, '[]'),
    'manifest_sha256', suite.manifest_sha256, 'draft_manifest_sha256', preview,
    'manifest_format', suite.freeze_manifest->'format', 'frozen_at', suite.frozen_at,
    'frozen_by', suite.frozen_by, 'final_unsealed_at', suite.final_unsealed_at);
END;
$$;

CREATE FUNCTION evidence_eval_review_group(tenant uuid, suite_kind text, item evidence_evaluation_items, alias_id uuid)
RETURNS TABLE (group_sha256 text, alias_review_id uuid) LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
  keys text[] := ARRAY[
    evidence_eval_hash(jsonb_build_array(suite_kind, 'family', evidence_eval_normalize(item.family_id))),
    evidence_eval_hash(jsonb_build_array(suite_kind, 'question', evidence_eval_normalize(item.question)))];
  groups text[];
  alias_group text;
  canonical text;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('evidence-eval-families:' || tenant, 0));
  IF alias_id IS NOT NULL THEN
    SELECT r.canonical_group_sha256, r.id INTO alias_group, alias_review_id
    FROM evidence_evaluation_items i
    JOIN evidence_evaluation_suites s ON (s.tenant_id, s.id) = (i.tenant_id, i.suite_id)
    JOIN evidence_evaluation_reviews r
      ON (r.tenant_id, r.suite_id, r.item_id, r.id) = (i.tenant_id, i.suite_id, i.id, i.review_event_id)
    JOIN evidence_collections c ON (c.tenant_id, c.id) = (s.tenant_id, s.collection_id)
    WHERE (i.tenant_id, i.id) = (tenant, alias_id) AND i.id <> item.id
      AND s.kind = suite_kind AND c.deleted_at IS NULL AND r.decision = 'approve'
      AND evidence_eval_item_visible(s, i);
    IF alias_group IS NULL THEN RETURN; END IF;
  END IF;
  SELECT array_agg(DISTINCT canonical_group_sha256) INTO groups
  FROM evidence_evaluation_family_keys k WHERE k.tenant_id = tenant AND k.key_sha256 = ANY(keys);
  IF cardinality(groups) > 1 OR (groups[1] IS NOT NULL AND alias_group <> groups[1]) THEN
    RETURN;
  END IF;
  canonical := coalesce(groups[1], alias_group, keys[1]);
  INSERT INTO evidence_evaluation_family_keys (tenant_id, key_sha256, canonical_group_sha256)
  SELECT tenant, key, canonical FROM unnest(keys) key ON CONFLICT DO NOTHING;
  group_sha256 := canonical;
  RETURN NEXT;
END;
$$;

CREATE FUNCTION evidence_eval_freeze_error(suite evidence_evaluation_suites, manifest jsonb)
RETURNS text LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
  entries jsonb := manifest->'items';
  development integer;
  final_count integer;
  historical integer;
  attacks integer;
BEGIN
  SELECT count(*) FILTER (WHERE item->>'split' = 'development'),
    count(*) FILTER (WHERE item->>'split' = 'final'),
    count(*) FILTER (WHERE item->>'split' = 'historical'),
    count(*) FILTER (WHERE item->>'split' = 'adversarial')
    INTO development, final_count, historical, attacks FROM jsonb_array_elements(entries) item;
  IF (suite.kind = 'gold' AND ((development, final_count, historical) NOT IN ((40, 20, 0), (80, 20, 20))
      OR attacks <> 0))
      OR (suite.kind = 'adversarial' AND (attacks <> 30 OR jsonb_array_length(entries) <> 30)) THEN
    RETURN 'invalid_split';
  END IF;
  IF EXISTS (SELECT FROM jsonb_array_elements(entries) item
      WHERE item->'review'->>'decision' IS DISTINCT FROM 'approve')
    OR EXISTS (SELECT FROM evidence_evaluation_items i JOIN evidence_evaluation_reviews r
      ON (r.tenant_id, r.suite_id, r.item_id, r.id) = (i.tenant_id, i.suite_id, i.id, i.review_event_id)
      WHERE (i.tenant_id, i.suite_id) = (suite.tenant_id, suite.id)
        AND r.item_sha256 <> evidence_eval_item_hash(i)) THEN
    RETURN 'reviews_required';
  END IF;
  IF EXISTS (SELECT FROM jsonb_array_elements(entries) item GROUP BY item->>'canonical_group_sha256'
      HAVING count(DISTINCT item->>'split') > 1)
    OR EXISTS (SELECT FROM jsonb_array_elements(entries) item GROUP BY item->>'question_fingerprint'
      HAVING count(*) > 1) THEN
    RETURN 'family_split_conflict';
  END IF;
  IF EXISTS (SELECT FROM jsonb_array_elements(entries) item WHERE item->>'split' = 'historical'
    AND NOT EXISTS (SELECT FROM evidence_evaluation_exposures x WHERE x.tenant_id = suite.tenant_id
      AND x.source_family_key = item->>'source_family_key'
      AND x.canonical_group_sha256 = item->>'canonical_group_sha256' AND x.exposure_kind = 'final')) THEN
    RETURN 'historical_exposure_required';
  END IF;
  RETURN NULL;
END;
$$;

CREATE FUNCTION evidence_eval_write(session_hash text, csrf text, tenant uuid, operation_name text,
  target_suite uuid, target_item uuid, idem_key text, input jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
  suite evidence_evaluation_suites%ROWTYPE;
  item evidence_evaluation_items%ROWTYPE;
  entry jsonb;
  collection uuid;
  suite_kind text;
  item_hash text;
  expected_hash text;
  versions uuid[];
  manifest jsonb;
  manifest_hash text;
  disclosure jsonb;
  review evidence_evaluation_reviews%ROWTYPE;
  canonical text;
  alias_id uuid;
  alias_review_id uuid;
  validation_error text;
  fingerprint text;
  replay idempotency_records%ROWTYPE;
  response jsonb;
BEGIN
  actor := evidence_ingestion_editor(session_hash, csrf, tenant);
  IF actor IS NULL THEN RETURN '{"error":"write_denied"}'; END IF;
  IF operation_name = 'evaluation_freeze' AND NOT EXISTS (SELECT FROM memberships m
    WHERE (m.tenant_id, m.user_id) = (tenant, actor) AND m.role = 'owner') THEN
    RETURN '{"error":"owner_required"}';
  END IF;
  IF coalesce(operation_name, '') NOT IN ('evaluation_register', 'evaluation_revise', 'evaluation_review', 'evaluation_freeze')
      OR jsonb_typeof(input) IS DISTINCT FROM 'object' OR octet_length(input::text) > 2097152
      OR (operation_name <> 'evaluation_revise' AND coalesce(length(idem_key), 0) NOT BETWEEN 8 AND 128) THEN
    RETURN '{"error":"invalid_input"}';
  END IF;

  IF operation_name = 'evaluation_register' THEN
    collection := (input->>'collection_id')::uuid;
  ELSE
    SELECT s.* INTO suite FROM evidence_evaluation_suites s
      WHERE (s.tenant_id, s.id) = (tenant, target_suite) FOR UPDATE;
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    collection := suite.collection_id;
  END IF;
  PERFORM FROM evidence_collections c WHERE (c.tenant_id, c.id) = (tenant, collection)
    AND c.deleted_at IS NULL FOR SHARE;
  IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;

  IF operation_name <> 'evaluation_revise' THEN
    fingerprint := evidence_eval_hash(jsonb_build_array(target_suite, target_item, input));
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array(tenant, actor, operation_name, idem_key)::text, 0));
    SELECT * INTO replay FROM idempotency_records r
      WHERE (r.tenant_id, r.principal_id, r.operation, r.key) = (tenant, actor, operation_name, idem_key);
    IF FOUND THEN
      IF replay.request_hash <> fingerprint THEN RETURN '{"error":"idempotency_conflict"}'; END IF;
      IF replay.expires_at <= clock_timestamp() THEN RETURN '{"error":"idempotency_expired"}'; END IF;
      IF operation_name <> 'evaluation_review' THEN RETURN replay.response_body; END IF;
    END IF;
  END IF;
  IF operation_name <> 'evaluation_register' AND suite.status <> 'draft' THEN
    RETURN '{"error":"suite_frozen"}';
  END IF;

  IF operation_name IN ('evaluation_revise', 'evaluation_review') THEN
    SELECT i.* INTO item FROM evidence_evaluation_items i WHERE (i.tenant_id, i.suite_id, i.id) = (tenant, target_suite, target_item);
    IF NOT FOUND THEN RETURN '{"error":"not_found"}'; END IF;
    item_hash := evidence_eval_item_hash(item);
    expected_hash := input->>'item_sha256';
    IF item_hash IS DISTINCT FROM expected_hash THEN RETURN '{"error":"item_changed"}'; END IF;
  END IF;

  IF operation_name = 'evaluation_review' THEN
    IF NOT evidence_eval_item_valid(suite.kind, item) THEN RETURN '{"error":"invalid_input"}'; END IF;
    PERFORM evidence_lock_index_sources(tenant, collection, evidence_eval_version_ids(item.labels));
    IF NOT evidence_eval_sources_visible(tenant, collection, item.labels) THEN
      RETURN '{"error":"source_scope_unavailable"}';
    END IF;
    IF replay.id IS NOT NULL THEN RETURN replay.response_body; END IF;
  END IF;

  IF operation_name IN ('evaluation_register', 'evaluation_revise') THEN
    IF operation_name = 'evaluation_register' THEN
      suite_kind := input->>'kind';
      IF coalesce(suite_kind, '') NOT IN ('gold', 'adversarial')
          OR coalesce(length(btrim(input->>'name')), 0) NOT BETWEEN 1 AND 120
          OR input - ARRAY['collection_id', 'name', 'kind', 'items'] <> '{}'
          OR jsonb_typeof(input->'items') IS DISTINCT FROM 'array' THEN
        RETURN '{"error":"invalid_input"}';
      END IF;
      IF jsonb_array_length(input->'items') NOT BETWEEN 1 AND 120 THEN RETURN '{"error":"invalid_input"}'; END IF;
    ELSE
      suite_kind := suite.kind;
    END IF;
    FOR entry IN SELECT value FROM jsonb_array_elements(CASE operation_name WHEN 'evaluation_register'
      THEN input->'items' ELSE jsonb_build_array(input->'item') END) LOOP
      IF NOT evidence_eval_item_valid(suite_kind, entry) THEN RETURN '{"error":"invalid_input"}'; END IF;
    END LOOP;
    SELECT array_agg(DISTINCT v.id ORDER BY v.id) INTO versions
    FROM jsonb_array_elements(CASE operation_name WHEN 'evaluation_register'
      THEN input->'items' ELSE jsonb_build_array(input->'item') END) candidate
    CROSS JOIN LATERAL unnest(evidence_eval_version_ids(candidate->'labels')) v(id);
    PERFORM evidence_lock_index_sources(tenant, collection, versions);
    FOR entry IN SELECT value FROM jsonb_array_elements(CASE operation_name WHEN 'evaluation_register'
      THEN input->'items' ELSE jsonb_build_array(input->'item') END) LOOP
      IF NOT evidence_eval_sources_visible(tenant, collection, entry->'labels') THEN
        RETURN '{"error":"source_scope_unavailable"}';
      END IF;
    END LOOP;
  END IF;

  CASE operation_name
    WHEN 'evaluation_register' THEN
      INSERT INTO evidence_evaluation_suites (tenant_id, collection_id, name, kind, status, created_by)
        VALUES (tenant, collection, input->>'name', suite_kind, 'draft', actor) RETURNING * INTO suite;
      INSERT INTO evidence_evaluation_items (tenant_id, suite_id, family_id, split, question, labels, authored_by)
        SELECT tenant, suite.id, candidate->>'family_id', candidate->>'split',
          candidate->>'question', candidate->'labels', actor FROM jsonb_array_elements(input->'items') candidate;
      response := jsonb_build_object('id', suite.id, 'status', 'draft');
    WHEN 'evaluation_revise' THEN
      entry := input->'item';
      UPDATE evidence_evaluation_items i SET family_id = entry->>'family_id', split = entry->>'split',
        question = entry->>'question', labels = entry->'labels', revision = i.revision + 1,
        authored_by = actor, reviewed_by = NULL, reviewed_at = NULL, review_event_id = NULL
      WHERE (i.tenant_id, i.suite_id, i.id) = (tenant, suite.id, item.id) RETURNING * INTO item;
      response := jsonb_build_object('id', item.id, 'item_sha256', evidence_eval_item_hash(item), 'revision', item.revision);
    WHEN 'evaluation_review' THEN
      IF input - ARRAY['item_sha256', 'decision', 'human_review_confirmed', 'comment', 'canonical_item_id'] <> '{}'
          OR input->'human_review_confirmed' IS DISTINCT FROM 'true'::jsonb
          OR coalesce(input->>'decision', '') NOT IN ('approve', 'reject')
          OR length(coalesce(input->>'comment', '')) > 2000 THEN RETURN '{"error":"invalid_input"}'; END IF;
      alias_id := (input->>'canonical_item_id')::uuid;
      IF input->>'decision' = 'approve' THEN
        SELECT g.group_sha256, g.alias_review_id INTO canonical, alias_review_id
        FROM evidence_eval_review_group(tenant, suite.kind, item, alias_id) g;
        IF canonical IS NULL THEN RETURN '{"error":"canonical_family_conflict"}'; END IF;
      ELSIF alias_id IS NOT NULL THEN
        RETURN '{"error":"invalid_input"}';
      END IF;
      INSERT INTO evidence_evaluation_reviews (tenant_id, suite_id, item_id, item_sha256, item_snapshot, decision,
        reviewer_id, canonical_group_sha256, alias_item_id, alias_review_event_id, comment)
      VALUES (tenant, suite.id, item.id, item_hash, evidence_eval_item_snapshot(item), input->>'decision', actor, canonical, alias_id,
        alias_review_id, coalesce(input->>'comment', '')) RETURNING * INTO review;
      UPDATE evidence_evaluation_items i SET review_event_id = review.id,
        reviewed_by = CASE WHEN review.decision = 'approve' THEN actor END,
        reviewed_at = CASE WHEN review.decision = 'approve' THEN review.reviewed_at END
      WHERE (i.tenant_id, i.suite_id, i.id) = (tenant, suite.id, item.id);
      response := jsonb_build_object('id', item.id, 'review_id', review.id, 'item_sha256', item_hash,
        'decision', review.decision, 'reviewer_id', actor, 'reviewed_at', review.reviewed_at);
    WHEN 'evaluation_freeze' THEN
      IF input - ARRAY['manifest_sha256', 'disclosure'] <> '{}'
          OR coalesce(input->>'manifest_sha256', '') !~ '^[0-9a-f]{64}$' THEN
        RETURN '{"error":"invalid_input"}';
      END IF;
      disclosure := input->'disclosure';
      IF (jsonb_typeof(disclosure) IS DISTINCT FROM 'object'
          OR disclosure - ARRAY['status', 'notes'] <> '{}'
          OR coalesce(disclosure->>'status', '') NOT IN ('none_declared', 'known', 'uncertain')
          OR jsonb_typeof(disclosure->'notes') IS DISTINCT FROM 'string'
          OR length(disclosure->>'notes') > 2000
          OR (disclosure->>'status' <> 'none_declared' AND length(btrim(disclosure->>'notes')) = 0)) THEN
        RETURN '{"error":"invalid_input"}';
      END IF;
      IF EXISTS (SELECT FROM evidence_evaluation_items i WHERE (i.tenant_id, i.suite_id) = (tenant, suite.id)
        AND NOT evidence_eval_item_valid(suite.kind, i)) THEN
        RETURN '{"error":"invalid_input"}';
      END IF;
      SELECT array_agg(DISTINCT v.id ORDER BY v.id) INTO versions FROM evidence_evaluation_items i
      CROSS JOIN LATERAL unnest(evidence_eval_version_ids(i.labels)) v(id)
      WHERE (i.tenant_id, i.suite_id) = (tenant, suite.id);
      PERFORM evidence_lock_index_sources(tenant, collection, versions);
      IF EXISTS (SELECT FROM evidence_evaluation_items i WHERE (i.tenant_id, i.suite_id) = (tenant, suite.id)
        AND NOT evidence_eval_sources_visible(tenant, collection, i.labels)) THEN
        RETURN '{"error":"source_scope_unavailable"}';
      END IF;
      manifest := evidence_eval_manifest(suite);
      manifest_hash := evidence_eval_hash(manifest);
      IF manifest_hash IS DISTINCT FROM input->>'manifest_sha256' THEN RETURN '{"error":"manifest_changed"}'; END IF;
      validation_error := evidence_eval_freeze_error(suite, manifest);
      IF validation_error IS NOT NULL THEN RETURN jsonb_build_object('error', validation_error); END IF;
      UPDATE evidence_evaluation_suites s SET status = 'frozen', manifest_sha256 = manifest_hash,
        frozen_by = actor, frozen_at = clock_timestamp(), freeze_manifest = manifest,
        freeze_disclosure = jsonb_build_object('recorded_by', actor, 'declaration', disclosure,
          'freezer_reviewed_final_items', EXISTS (SELECT FROM jsonb_array_elements(manifest->'items') reviewed
            WHERE reviewed->>'split' = 'final' AND reviewed->'review'->>'reviewer_id' = actor::text))
      WHERE (s.tenant_id, s.id) = (tenant, suite.id) RETURNING * INTO suite;
      response := jsonb_build_object('id', suite.id, 'status', suite.status, 'manifest_sha256', manifest_hash);
  END CASE;

  INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id, details)
  VALUES (tenant, actor, operation_name,
    CASE WHEN item.id IS NULL THEN 'evaluation_suite' ELSE 'evaluation_item' END,
    coalesce(item.id, suite.id), gen_random_uuid(), response - ARRAY['reviewed_at']);
  IF operation_name <> 'evaluation_revise' THEN
    INSERT INTO idempotency_records (tenant_id, principal_id, operation, key, request_hash, response_status,
      response_body, expires_at) VALUES (tenant, actor, operation_name, idem_key, fingerprint,
      CASE WHEN operation_name = 'evaluation_register' THEN 201 ELSE 200 END, response, clock_timestamp() + interval '24 hours');
  END IF;
  RETURN response;
EXCEPTION WHEN invalid_text_representation THEN
  RETURN '{"error":"invalid_input"}';
END;
$$;

CREATE FUNCTION evidence_eval_guard()
RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
  IF TG_TABLE_NAME = 'evidence_evaluation_items' THEN
    IF EXISTS (SELECT FROM evidence_evaluation_suites s
      WHERE (s.tenant_id, s.id) = (coalesce(NEW.tenant_id, OLD.tenant_id), coalesce(NEW.suite_id, OLD.suite_id))
        AND s.status = 'draft' FOR UPDATE)
      AND (TG_OP <> 'UPDATE' OR (OLD.tenant_id, OLD.suite_id, OLD.id) = (NEW.tenant_id, NEW.suite_id, NEW.id)) THEN
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END IF;
  ELSIF TG_TABLE_NAME = 'evidence_evaluation_suites' THEN
    IF OLD.status = 'draft' THEN
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.status = 'frozen' AND NEW.status = 'consumed'
      AND OLD.final_unsealed_at IS NULL AND NEW.final_unsealed_at IS NOT NULL
      AND to_jsonb(NEW) - ARRAY['status', 'final_unsealed_at'] = to_jsonb(OLD) - ARRAY['status', 'final_unsealed_at'] THEN
      RETURN NEW;
    END IF;
  END IF;
  RAISE EXCEPTION 'evaluation registry history is immutable' USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER evidence_eval_items_draft BEFORE INSERT OR UPDATE OR DELETE ON evidence_evaluation_items
  FOR EACH ROW EXECUTE FUNCTION evidence_eval_guard();
CREATE TRIGGER evidence_eval_suite_immutable BEFORE UPDATE OR DELETE ON evidence_evaluation_suites
  FOR EACH ROW EXECUTE FUNCTION evidence_eval_guard();
CREATE TRIGGER evidence_eval_reviews_immutable BEFORE UPDATE OR DELETE ON evidence_evaluation_reviews
  FOR EACH ROW EXECUTE FUNCTION evidence_eval_guard();
CREATE TRIGGER evidence_eval_family_keys_immutable BEFORE UPDATE OR DELETE ON evidence_evaluation_family_keys
  FOR EACH ROW EXECUTE FUNCTION evidence_eval_guard();

REVOKE ALL ON FUNCTION evidence_eval_hash(jsonb), evidence_eval_normalize(text),
  evidence_eval_item_snapshot(evidence_evaluation_items), evidence_eval_item_hash(evidence_evaluation_items),
  evidence_eval_version_ids(jsonb),
  evidence_eval_source_manifest(uuid, uuid, jsonb), evidence_eval_sources_visible(uuid, uuid, jsonb),
  evidence_eval_item_valid(text, jsonb), evidence_eval_item_valid(text, evidence_evaluation_items),
  evidence_eval_item_visible(evidence_evaluation_suites, evidence_evaluation_items),
  evidence_eval_manifest(evidence_evaluation_suites),
  evidence_eval_read(text, uuid, uuid), evidence_eval_review_group(uuid, text, evidence_evaluation_items, uuid),
  evidence_eval_freeze_error(evidence_evaluation_suites, jsonb),
  evidence_eval_write(text, text, uuid, text, uuid, uuid, text, jsonb), evidence_eval_guard()
FROM PUBLIC, :"runtime_role";
GRANT EXECUTE ON FUNCTION evidence_eval_read(text, uuid, uuid),
  evidence_eval_write(text, text, uuid, text, uuid, uuid, text, jsonb) TO :"runtime_role";
