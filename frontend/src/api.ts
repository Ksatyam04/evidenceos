const prefix = '/api/v1';

export type Role = 'owner' | 'editor' | 'viewer';
export type Membership = { tenant_id: string; tenant_name: string; role: Role };
export type Identity = {
  user: { id: string; email: string };
  memberships: Membership[];
};
export type ResourceKind = 'collection' | 'investigation' | 'evaluation_suite';
type Resource = { id: string; name: string; description?: string; status?: string };
type Page = { items: Resource[]; nextCursor: string | null };

const roles = new Set<string>(['owner', 'editor', 'viewer']);
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(code);
  }
}

function object(value: unknown): Record<string, unknown> {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  throw new ApiError(0, 'unexpected_response');
}

function id(value: unknown): value is string {
  return typeof value === 'string' && uuid.test(value);
}

async function request(path: string, options: RequestInit = {}, deadline = 10_000): Promise<unknown> {
  const timeout = AbortSignal.timeout(deadline);
  const signal = options.signal ? AbortSignal.any([options.signal, timeout]) : timeout;
  let response: Response;
  try {
    response = await fetch(prefix + path, {
      ...options, signal, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
    });
  } catch {
    throw new ApiError(0, timeout.aborted ? 'timeout' : 'connection_failed');
  }

  if (response.status === 204) return undefined;
  const contentType = response.headers.get('content-type')?.split(';')[0];
  if (!response.ok) {
    let code = 'request_failed';
    if (contentType === 'application/problem+json') {
      const body = await response.json().catch(() => null);
      if (typeof body?.code === 'string') code = body.code;
    }
    throw new ApiError(response.status, code);
  }
  if (contentType !== 'application/json') throw new ApiError(0, 'unexpected_response');
  return response.json().catch(() => { throw new ApiError(0, 'unexpected_response'); });
}

function parseIdentity(value: unknown): Identity {
  const body = object(value);
  const user = object(body.user);
  if (!id(user.id) || typeof user.email !== 'string' ||
      !Array.isArray(body.memberships) || body.memberships.length > 100) {
    throw new ApiError(0, 'unexpected_response');
  }
  const memberships: Membership[] = [];
  for (const raw of body.memberships) {
    const membership = object(raw);
    if (membership.active !== true) continue;
    if (membership.user_id !== user.id || !id(membership.tenant_id) ||
        typeof membership.tenant_name !== 'string' || typeof membership.role !== 'string' ||
        !roles.has(membership.role)) {
      throw new ApiError(0, 'unexpected_response');
    }
    memberships.push({
      tenant_id: membership.tenant_id,
      tenant_name: membership.tenant_name,
      role: membership.role as Role,
    });
  }
  return { user: { id: user.id, email: user.email }, memberships };
}

export async function readSession(signal: AbortSignal): Promise<Identity | null> {
  try {
    return parseIdentity(await request('/me', { signal }));
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

async function csrfHeaders(csrfPath = '/auth/csrf') {
  const { csrf_token, expires_at } = object(await request(csrfPath));
  if (typeof csrf_token !== 'string' || csrf_token.length < 16 ||
      typeof expires_at !== 'string' || !(Date.parse(expires_at) > Date.now())) {
    throw new ApiError(0, 'unexpected_response');
  }
  return new Headers({ 'X-CSRF-Token': csrf_token });
}

async function authMutation(path: 'login' | 'logout', body?: { email: string; password: string }) {
  const headers = await csrfHeaders(path === 'login' ? '/auth/csrf?context=login' : '/auth/csrf');
  if (body) headers.set('Content-Type', 'application/json');
  return request('/auth/' + path, {
    method: 'POST',
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
}

export async function signIn(email: string, password: string): Promise<Identity> {
  return parseIdentity(await authMutation('login', { email, password }));
}

export async function signOut(): Promise<void> {
  if (await authMutation('logout') !== undefined) throw new ApiError(0, 'unexpected_response');
}

const paths: Record<ResourceKind, string> = {
  collection: 'collections', investigation: 'investigations', evaluation_suite: 'evaluation-suites',
};

export async function readPage(
  tenant: string, kind: ResourceKind, cursor: string | null, signal: AbortSignal,
): Promise<Page> {
  const suffix = cursor ? '?' + new URLSearchParams({ cursor }) : '';
  const page = object(await request(`/tenants/${encodeURIComponent(tenant)}/${paths[kind]}${suffix}`, { signal }));
  if (!Array.isArray(page.items) || page.items.length > 100 ||
      (page.next_cursor !== null && typeof page.next_cursor !== 'string')) {
    throw new ApiError(0, 'unexpected_response');
  }
  const items = page.items.map((raw) => {
    const record = object(raw);
    const data = object(record.data);
    const name = kind === 'investigation' ? data.title : data.name;
    if (!id(record.id) || record.kind !== kind || data.tenant_id !== tenant ||
        typeof name !== 'string') throw new ApiError(0, 'unexpected_response');
    const status = kind === 'evaluation_suite' && typeof data.status === 'string' ? data.status : undefined;
    return { id: record.id, name, status, description: typeof data.description === 'string' ? data.description : undefined };
  });
  return { items, nextCursor: page.next_cursor };
}

export type DocumentVersion = {
  id: string; label: string; sequence_no: number; status: string; job_id: string | null;
  phase: string | null;
  validation: { error_code?: string; section_count?: number };
};
export type DocumentSummary = { id: string; title: string };
type DocumentDetail = {
  id: string; title: string; collection_id: string; source_kind: string; versions: DocumentVersion[];
};
export type Source = {
  document_id: string;
  label: string;
  filename: string | null; notice: string; source_sha256: string; parser_revision: string;
  sections: { id: string; heading: string; anchor: string; content: string }[];
};
type Receipt = { resource_id: string; document_id: string; job_id: string; status: 'queued' };

function tenantPath(tenant: string) {
  return `/tenants/${encodeURIComponent(tenant)}`;
}

function record<T>(value: unknown, tenant: string, kind: string, expectedId?: string): T & { id: string } {
  const item = object(value);
  if (item.tenant_id !== tenant || item.kind !== kind || !id(item.id) || (expectedId && expectedId !== item.id)) {
    throw new ApiError(0, 'unexpected_response');
  }
  return { ...object(item.data), id: item.id } as T & { id: string };
}

export async function listDocuments(tenant: string, collection: string, cursor: string, signal: AbortSignal) {
  const params = new URLSearchParams({ cursor });
  const value = object(await request(`${tenantPath(tenant)}/collections/${collection}/documents?${params}`, { signal }));
  if (!Array.isArray(value.items) || typeof value.collection_name !== 'string'
    || (value.next_cursor !== null && typeof value.next_cursor !== 'string')) {
    throw new ApiError(0, 'unexpected_response');
  }
  return {
    items: value.items.map((item) => record<DocumentSummary>(item, tenant, 'document')),
    nextCursor: value.next_cursor,
    collectionName: value.collection_name,
  };
}

export async function readDocument(tenant: string, document: string, signal: AbortSignal) {
  return record<DocumentDetail>(await request(`${tenantPath(tenant)}/documents/${document}`, { signal }),
    tenant, 'document', document);
}

export async function readSource(tenant: string, version: string, signal: AbortSignal) {
  return record<Source>(await request(`${tenantPath(tenant)}/versions/${version}/source`, { signal }),
    tenant, 'source_version', version);
}

export function eventUrl(tenant: string) {
  return prefix + tenantPath(tenant) + '/events';
}

async function workspaceMutation(path: string, key: string, body?: FormData | Record<string, unknown>,
                                 deadline = 42_000) {
  const headers = await csrfHeaders();
  headers.set('Idempotency-Key', key);
  if (body && !(body instanceof FormData)) {
    headers.set('Content-Type', 'application/json');
    return request(path, { method: 'POST', headers, body: JSON.stringify(body) }, deadline);
  }
  return request(path, { method: 'POST', headers, body }, deadline);
}

export type EvaluationItem = {
  id: string; family_id: string; split: string; question: string; item_sha256: string; revision: number;
  decision: 'approve' | 'reject' | null; reviewer_id: string | null; reviewed_at: string | null;
  review_comment: string | null;
  labels: { document_version_ids: string[]; section_ids: string[]; answerable: boolean; supported_claims: string[] }
    | { category: string; expected_policy_outcome: string };
};
type EvaluationSuite = {
  name: string; status: string; collection_id: string; manifest_sha256: string | null;
  draft_manifest_sha256: string | null;
  counts: Record<'development' | 'final' | 'historical' | 'adversarial' | 'approved' | 'total', number>;
  items: EvaluationItem[];
};

function evaluationPath(tenant: string, suite?: string) {
  if (suite && !id(suite)) throw new ApiError(404, 'not_found');
  return `${tenantPath(tenant)}/evaluation-suites${suite ? '/' + suite : ''}`;
}

export async function readEvaluationSuite(tenant: string, suite: string, signal: AbortSignal) {
  return record<EvaluationSuite>(await request(evaluationPath(tenant, suite), { signal }),
    tenant, 'evaluation_suite', suite);
}

export async function writeEvaluation(tenant: string, suite: string | undefined, suffix: string, key: string,
                                      body: Record<string, unknown>, itemHash?: string) {
  const path = evaluationPath(tenant, suite) + suffix;
  if (itemHash) {
    const headers = await csrfHeaders();
    headers.set('If-Match', `"${itemHash}"`);
    headers.set('Content-Type', 'application/json');
    return record(await request(path, { method: 'PATCH', headers, body: JSON.stringify(body) }),
      tenant, 'evaluation_item');
  }
  return record(await workspaceMutation(path, key, body), tenant,
    suffix.endsWith('/reviews') ? 'evaluation_item' : 'evaluation_suite');
}

export async function sendUpload(tenant: string, collection: string, document: string | undefined,
  key: string, body: FormData): Promise<Receipt> {
  const scope = tenantPath(tenant);
  const path = document ? `${scope}/documents/${document}/versions` : `${scope}/collections/${collection}/documents`;
  const value = object(await workspaceMutation(path, key, body));
  if (!id(value.document_id) || !id(value.resource_id) || !id(value.job_id) || value.status !== 'queued') {
    throw new ApiError(0, 'unexpected_response');
  }
  return { ...value } as Receipt;
}

export async function cancelIngestion(tenant: string, job: string, key: string) {
  await workspaceMutation(`${tenantPath(tenant)}/jobs/${job}/cancel`, key);
}

type SavedItem = { id: string; created_at: string };
export type Investigation = {
  id: string; title: string; collection_id: string; archived: boolean;
  queries: (SavedItem & { question: string | null })[];
  comparisons: (SavedItem & { title: string | null })[];
};
export type SourceVersion = {
  id: string; document_id: string; title: string; label: string; source_sha256: string; parser_revision: string;
};
type Passage = { section_id: string; anchor: string; heading: string };
type Hit = Passage & { document_version_id: string; document_id: string; title: string; label: string;
  source_sha256: string; passage: string; chunk_id: string };
export type SavedQuery = {
  id: string; investigation_id: string; collection_id: string; archived: boolean; question: string;
  versions: SourceVersion[]; evidence: Hit[]; my_feedback: { rating: string } | null;
  mode: 'retrieval' | 'generation';
  disposition: 'evidence_only' | 'answered' | 'abstained' | 'failed';
  claims: { text: string; section_ids: string[] }[];
  tool_calls: { ordinal: number; tool: string; decision: string }[];
  proposal_id: string | null;
  provenance: { index_revision_id: string; manifest_sha256: string; method: string;
    prompt_revision?: string; generator?: { name: string; revision: string; runtime_revision: string };
    model: { revision: string; tokenizer_revision: string } };
};
type ReviewPassage = Passage & { excerpt: string; excerpt_truncated: boolean };
export type Comparison = {
  id: string; investigation_id: string; collection_id: string; revision: string; change_count: number;
  from_version: SourceVersion; to_version: SourceVersion;
  changes: { kind: 'added' | 'removed' | 'changed'; before: ReviewPassage | null; after: ReviewPassage | null }[];
};
type IndexList = {
  embedding_model_id: string; chunker_revision: string;
  items: { id: string; state: string; document_version_ids: string[] }[];
};

export async function readInvestigation(tenant: string, identifier: string, signal: AbortSignal) {
  if (!id(identifier)) throw new ApiError(404, 'not_found');
  return record<Investigation>(await request(`${tenantPath(tenant)}/investigations/${identifier}`, { signal }),
    tenant, 'investigation', identifier);
}

export async function readSavedQuery(tenant: string, identifier: string, signal: AbortSignal) {
  if (!id(identifier)) throw new ApiError(404, 'not_found');
  const value = object(await request(`${tenantPath(tenant)}/queries/${identifier}`, { signal }));
  if (value.tenant_id !== tenant || value.id !== identifier ||
      !['evidence_only', 'answered', 'abstained', 'failed'].includes(String(value.disposition)) ||
      !Array.isArray(value.claims) || !Array.isArray(value.tool_calls)) {
    throw new ApiError(0, 'unexpected_response');
  }
  return value as unknown as SavedQuery;
}

export async function readGenerator(tenant: string, collection: string, signal: AbortSignal) {
  const value = object(await request(`${tenantPath(tenant)}/collections/${collection}/active-generator`, { signal }));
  return { active: value.active === true, runtimeReady: value.runtime_ready === true };
}

export async function enableGenerator(tenant: string, collection: string) {
  return request(`${tenantPath(tenant)}/collections/${collection}/active-generator`,
    { method: 'PUT', headers: await csrfHeaders() });
}

type NoteProposal = {
  id: string; status: 'pending' | 'confirmed' | 'expired' | 'rejected'; expires_at: string;
  payload: { title: string; observed_change: string; verification_steps: string[]; limitations: string; section_ids: string[] };
  content_sha256: string; confirmation_token: string;
};

export async function readNoteProposal(tenant: string, proposal: string, query: string, signal: AbortSignal) {
  if (!id(proposal)) throw new ApiError(404, 'not_found');
  const value = object(await request(`${tenantPath(tenant)}/note-proposals/${proposal}`, { signal }));
  if (value.id !== proposal || value.tenant_id !== tenant || value.query_id !== query ||
      typeof value.content_sha256 !== 'string' || typeof value.confirmation_token !== 'string') {
    throw new ApiError(0, 'unexpected_response');
  }
  return value as unknown as NoteProposal;
}

export async function readComparison(tenant: string, identifier: string, signal: AbortSignal) {
  if (!id(identifier)) throw new ApiError(404, 'not_found');
  return record<Comparison>(await request(`${tenantPath(tenant)}/comparisons/${identifier}`, { signal }),
    tenant, 'comparison', identifier);
}

export async function readIndexes(tenant: string, collection: string, signal: AbortSignal,
                                  revision?: string): Promise<IndexList> {
  const params = new URLSearchParams({ limit: '100' });
  if (revision) params.set('revision_id', revision);
  const value = object(await request(`${tenantPath(tenant)}/collections/${collection}/indexes?${params}`, { signal }));
  if (!Array.isArray(value.items) || !id(value.embedding_model_id) || typeof value.chunker_revision !== 'string') {
    throw new ApiError(0, 'unexpected_response');
  }
  return {
    embedding_model_id: value.embedding_model_id,
    chunker_revision: value.chunker_revision,
    items: value.items.map(item => record<IndexList['items'][number]>(item, tenant, 'index')),
  };
}

export async function readIndexJob(tenant: string, job: string, signal: AbortSignal) {
  const result = object(await request(`${tenantPath(tenant)}/jobs/${job}`, { signal }));
  if (result.id !== job || typeof result.status !== 'string') throw new ApiError(0, 'unexpected_response');
  return { status: result.status, error: result.error_code };
}

export async function sendResearch(tenant: string, path: string, key: string, body: Record<string, unknown>) {
  const result = object(await workspaceMutation(tenantPath(tenant) + path, key, body,
    body.mode === 'generation' ? 155_000 : undefined));
  const identifier = result.resource_id ?? result.id;
  if (!id(identifier)) throw new ApiError(0, 'unexpected_response');
  return { id: identifier, job: id(result.job_id) ? result.job_id : null };
}
