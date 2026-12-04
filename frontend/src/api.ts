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

async function workspaceMutation(path: string, key: string, body?: FormData) {
  const headers = await csrfHeaders();
  headers.set('Idempotency-Key', key);
  return request(path, { method: 'POST', headers, body }, 42_000);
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
