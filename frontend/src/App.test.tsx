import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { focusManager } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ComponentFixture } from './App';

const ready = { status: 'ok' };

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  vi.unstubAllGlobals();
});

const noSession = () => Response.json({ code: 'session_required' }, { status: 401 });

describe('isolated connection component fixtures with mocked HTTP', () => {
  it('shows pending status then displays the actual response', async () => {
    const request = vi.fn(async (path: string) => path === '/health/ready' ? Response.json(ready) : noSession());
    vi.stubGlobal('fetch', request);
    render(<ComponentFixture path="/connection" />);

    expect(screen.getByRole('status').textContent).toContain('Checking connection');
    expect(screen.getByRole('button').getAttribute('aria-disabled')).toBe('true');
    await screen.findByText('Local prerequisites ready');
    expect(screen.getByRole('button').getAttribute('aria-disabled')).toBe('false');
    expect(request).toHaveBeenCalledWith('/health/ready', expect.objectContaining({ cache: 'no-store' }));
  });

  it('shows the database failure and recovers after retry', async () => {
    const request = vi.fn()
      .mockResolvedValueOnce(Response.json({ code: 'database_unavailable' }, { status: 503 }))
      .mockResolvedValueOnce(Response.json(ready));
    vi.stubGlobal('fetch', (path: string) => path === '/health/ready' ? request() : Promise.resolve(noSession()));
    render(<ComponentFixture path="/connection" />);

    await screen.findByText('Database unavailable');
    fireEvent.click(screen.getByRole('button', { name: 'Check connection' }));
    await screen.findByText('Local prerequisites ready');
    expect(request).toHaveBeenCalledTimes(2);
  });

  it.each([
    () => Promise.reject(new TypeError('Disconnected')),
    () => Promise.resolve(Response.json({ status: 'ready' })),
  ])('treats a disconnected or unexpected API response as unavailable', async (request) => {
    vi.stubGlobal('fetch', (path: string) => path === '/health/ready' ? request() : Promise.resolve(noSession()));
    render(<ComponentFixture path="/connection" />);
    await screen.findByText('API unavailable');
  });
});

describe('isolated workspace component fixtures with mocked HTTP', () => {
  const user = { id: '00000000-0000-0000-0000-000000000001', email: 'viewer@example.com' };
  const tenant = '00000000-0000-0000-0000-000000000002';
  const member = { tenant_id: tenant, tenant_name: 'Synthetic workspace', role: 'viewer', user_id: user.id, active: true };

  it('loads a protected route through session failure and retry', async () => {
    const session = vi.fn()
      .mockRejectedValueOnce(new TypeError('Disconnected'))
      .mockResolvedValueOnce(Response.json({ user, memberships: [member] }));
    const request = vi.fn(async (path: string) => {
      if (path === '/api/v1/me') return session();
      if (path === '/health/ready') return Response.json(ready);
      return Response.json({ items: [], next_cursor: null });
    });
    vi.stubGlobal('fetch', request);
    render(<ComponentFixture path={`/workspaces/${tenant}/investigations`} />);
    expect(screen.getByText('Checking your session…')).toBeTruthy();
    await screen.findByRole('heading', { name: 'Session unavailable' });
    expect(request.mock.calls.some(([path]) => path.includes('/tenants/'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await screen.findByRole('heading', { name: 'No investigations yet' });
  });

  it('does not load a tenant with an inactive membership', async () => {
    const request = vi.fn(async (path: string) => path === '/api/v1/me'
      ? Response.json({ user, memberships: [{ ...member, active: false }] })
      : Response.json(ready));
    vi.stubGlobal('fetch', request);
    render(<ComponentFixture path={`/workspaces/${tenant}/collections`} />);
    await screen.findByRole('heading', { name: 'No active workspace' });
    expect(request.mock.calls.some(([path]) => path.includes('/tenants/'))).toBe(false);
  });

  it('clears protected content when a list reports an expired session', async () => {
    const session = vi.fn()
      .mockResolvedValueOnce(Response.json({ user, memberships: [member] }))
      .mockResolvedValueOnce(noSession());
    vi.stubGlobal('fetch', async (path: string) => {
      if (path === '/api/v1/me') return session();
      if (path === '/health/ready') return Response.json(ready);
      return noSession();
    });
    render(<ComponentFixture path={`/workspaces/${tenant}/collections`} />);
    await screen.findByRole('heading', { name: 'Sign in' });
    await screen.findByText('Your session ended. Sign in to continue.');
    expect(screen.queryByRole('link', { name: 'Collections' })).toBeNull();
  });

  it('requires explicit review and sends the exact draft confirmation', async () => {
    const query = '00000000-0000-0000-0000-000000000003';
    const proposal = '00000000-0000-0000-0000-000000000004';
    const note = '00000000-0000-0000-0000-000000000005';
    const queryUrl = `/api/v1/tenants/${tenant}/queries/${query}`;
    const proposalUrl = `/api/v1/tenants/${tenant}/note-proposals/${proposal}`;
    let contentHash = 'a'.repeat(64);
    let draftTitle = 'Relay cover change';
    const token = 'b'.repeat(64);
    const text = 'The relay cover in v2 is painted amber.';
    const request = vi.fn(async (path: string, _options: RequestInit) => {
      if (path === '/api/v1/me') return Response.json({ user, memberships: [{ ...member, role: 'editor' }] });
      if (path === '/health/ready') return Response.json(ready);
      if (path === '/api/v1/auth/csrf') return Response.json({
        csrf_token: 'synthetic-csrf-token', expires_at: '2099-01-01T00:00:00Z',
      });
      if (path === queryUrl) return Response.json({
        id: query, tenant_id: tenant, question: 'What color is the cover?', mode: 'generation', disposition: 'answered',
        claims: [{ text, section_ids: [] }], evidence: [], versions: [], archived: false,
        provenance: { method: 'bm25', model: { revision: 'synthetic', tokenizer_revision: 'synthetic' } },
        tool_calls: [{ ordinal: 1, tool: 'propose_change_note', decision: 'awaiting_confirmation' }],
        proposal_id: proposal, investigation_id: query, collection_id: tenant,
      });
      if (path === proposalUrl) return Response.json({
        id: proposal, tenant_id: tenant, query_id: query, status: 'pending',
        content_sha256: contentHash, confirmation_token: token, expires_at: '2099-01-01T00:00:00Z',
        payload: { title: draftTitle, observed_change: text, verification_steps: ['Check v2.'],
          limitations: '', section_ids: [] },
      });
      if (path === `${proposalUrl}/confirm`) return Response.json({ id: note }, { status: 201 });
      return Response.json({ items: [], next_cursor: null });
    });
    vi.stubGlobal('fetch', request);
    render(<ComponentFixture path={`/workspaces/${tenant}/investigations?result=${query}`} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Review exact draft' }));
    await screen.findByRole('heading', { name: 'Relay cover change' });
    const confirm = screen.getByRole<HTMLButtonElement>('button', { name: 'Confirm and save draft' });
    expect(confirm.disabled).toBe(true);
    expect(request.mock.calls.some(([path]) => path.endsWith('/confirm'))).toBe(false);
    const reviewed = screen.getByRole<HTMLInputElement>('checkbox', { name: 'I reviewed this exact proposal.' });
    fireEvent.click(reviewed);
    expect(confirm.disabled).toBe(false);
    // A changed response cannot carry the old review forward after a refetch.
    draftTitle = 'Revised relay cover change';
    contentHash = 'c'.repeat(64);
    focusManager.setFocused(false);
    focusManager.setFocused(true);
    await screen.findByRole('heading', { name: draftTitle });
    expect(reviewed.checked).toBe(false);
    expect(confirm.disabled).toBe(true);
    fireEvent.click(reviewed);
    fireEvent.click(confirm);
    await screen.findByText('Draft note saved.');
    const submitted = request.mock.calls.find(([path]) => path === `${proposalUrl}/confirm`);
    expect(JSON.parse(String(submitted?.[1].body))).toEqual({
      content_sha256: contentHash, confirmation_token: token, user_confirmed: true,
    });
  });
});
