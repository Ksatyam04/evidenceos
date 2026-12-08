import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import {
  BrowserRouter, MemoryRouter, Navigate, NavLink, Route, Routes,
  useLocation, useNavigate, useParams, useSearchParams,
} from 'react-router';
import { Connection, useConnection } from './Connection';
import { CollectionDocuments } from './Documents';
import { CreateEvaluationDraft, EvaluationScreen } from './Evaluation';
import { ComparisonScreen, CreateInvestigation, InvestigationScreen, SavedResult } from './Research';
import { ApiError, readPage, readSession, signIn, signOut, type Identity, type Membership, type ResourceKind } from './api';

const sections = [
  ['collections', 'Collections'],
  ['investigations', 'Investigations'],
  ['change-reviews', 'Change Reviews'],
  ['evaluation-registry', 'Evaluation Registry'],
  ['settings', 'Settings'],
] as const;
type Section = typeof sections[number][0];

const lists = {
  collections: { kind: 'collection', description: 'Find the source collections available to this workspace.', empty: 'No collections yet' },
  investigations: { kind: 'investigation', description: 'Open an investigation to search its sources and review saved evidence.', empty: 'No investigations yet' },
  'change-reviews': { kind: 'investigation', description: 'Open an investigation to compare versions and revisit its reports.', empty: 'No investigations yet' },
  'evaluation-registry': { kind: 'evaluation_suite', description: 'Review source evidence and freeze an approved suite.', empty: 'No evaluation suites yet' },
} satisfies Record<string, { kind: ResourceKind; description: string; empty: string }>;

function createQueryClient() {
  // Let fetch report a connection failure instead of pausing the initial query offline.
  return new QueryClient({ defaultOptions: { queries: { networkMode: 'always', retry: false, gcTime: 0 } } });
}

function tenantPath(tenant: string, section: Section = 'collections') {
  return `/workspaces/${tenant}/${section}`;
}

function Heading({ children }: { children: string }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const { pathname } = useLocation();
  useEffect(() => {
    document.title = `${children} · EvidenceOS`;
    heading.current?.focus();
  }, [children, pathname]);
  return <h1 ref={heading} tabIndex={-1}>{children}</h1>;
}

function Failure({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <section className="panel failure">
      <p role="alert">{message}</p>
      {onRetry && <button type="button" onClick={onRetry}>Try again</button>}
    </section>
  );
}

function signInMessage(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'invalid_credentials') return 'The email or password is incorrect.';
    if (error.status === 403) return 'Sign-in verification expired. Submit the form again.';
    if (error.status === 422) return 'Enter a valid email address and password.';
    if (error.status === 429) return 'Too many sign-in attempts. Wait a minute and try again.';
  }
  return 'Sign-in is unavailable. Check the connection and try again.';
}

function SignIn({ onSignIn, announcement }: { onSignIn: (identity: Identity) => void; announcement: string }) {
  const [email, setEmail] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const summary = useRef<HTMLParagraphElement>(null);
  const submitting = useRef(false);
  useEffect(() => { if (error) summary.current?.focus(); }, [error]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return;
    const password = event.currentTarget.elements.namedItem('password') as HTMLInputElement;
    submitting.current = true;
    setPending(true);
    setError('');
    try {
      onSignIn(await signIn(email.trim(), password.value));
    } catch (cause) {
      password.value = '';
      setError(signInMessage(cause));
    } finally {
      submitting.current = false;
      setPending(false);
    }
  }

  return (
    <div className="session-area">
      <div>
        <Heading>Sign in</Heading>
        <p className="intro">Open your local document research workspace.</p>
        {announcement && <p className="notice" role="status">{announcement}</p>}
      </div>
      <form className="panel sign-in" onSubmit={submit} aria-label="EvidenceOS sign in">
        <label htmlFor="email">Email address</label>
        <input id="email" name="email" type="email" autoComplete="username" required maxLength={254}
          value={email} onChange={(event) => setEmail(event.target.value)} readOnly={pending} />
        <label htmlFor="password">Password</label>
        <input id="password" name="password" type="password" autoComplete="current-password"
          required minLength={12} maxLength={128} readOnly={pending} />
        {error && <p ref={summary} tabIndex={-1} role="alert">{error}</p>}
        <button type="submit" disabled={pending}>{pending ? 'Signing in…' : 'Sign in'}</button>
      </form>
    </div>
  );
}

function ResourceList({ tenant, kind, description, empty, onUnauthorized, compare }: {
  tenant: string; kind: ResourceKind; description: string; empty: string; onUnauthorized: () => void; compare?: boolean;
}) {
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const cursor = cursors[cursors.length - 1];
  const page = useQuery({
    queryKey: [tenant, kind, cursor],
    queryFn: ({ signal }) => readPage(tenant, kind, cursor, signal),
  });
  const status = page.error instanceof ApiError ? page.error.status : undefined;
  const accessError = status === 401 || status === 403 || status === 404;
  const invalidCursor = page.error instanceof ApiError && page.error.code === 'invalid_cursor';
  useEffect(() => {
    if (accessError) onUnauthorized();
  }, [accessError, onUnauthorized]);

  return (
    <>
      <p className="intro">{description}</p>
      {page.isFetching ? <p className="panel" role="status">Loading workspace records…</p>
        : status === 401 ? <Failure message="The records could not be loaded with your current session."
          onRetry={() => void page.refetch()} />
        : status === 404 || status === 403 ? <Failure message="You no longer have access to this workspace." />
        : invalidCursor ? <Failure message="This page has expired. Return to the first page."
          onRetry={() => setCursors([null])} />
        : page.isError ? <Failure message="The records could not be loaded. Check the connection and try again."
          onRetry={() => void page.refetch()} />
        : page.data?.items.length ? (
          <ul className="record-list" aria-label="Workspace records">
            {page.data.items.map((item) => (
              <li key={item.id}>
                <h2>{kind === 'collection'
                  ? <NavLink to={`${tenantPath(tenant)}/${item.id}`}>{item.name}</NavLink>
                  : kind === 'investigation'
                    ? <NavLink to={`${tenantPath(tenant, 'investigations')}/${item.id}${compare ? '?mode=compare' : ''}`}>{item.name}</NavLink>
                    : <NavLink to={`${tenantPath(tenant, 'evaluation-registry')}/${item.id}`}>{item.name}</NavLink>}</h2>
                {item.description && <p>{item.description}</p>}
                {item.status && <p>{item.status}</p>}
              </li>
            ))}
          </ul>
        ) : <section className="panel empty"><h2>{empty}</h2></section>}
      {!accessError && (cursors.length > 1 || page.data?.nextCursor) && (
        <nav className="pagination" aria-label="Record pages">
          <button type="button" className="secondary" disabled={cursors.length === 1 || page.isFetching}
            onClick={() => setCursors((previous) => previous.slice(0, -1))}>Previous page</button>
          <span role="status">Page {cursors.length}</span>
          <button type="button" className="secondary" disabled={!page.data?.nextCursor || page.isFetching || page.isError}
            onClick={() => {
              const next = page.data?.nextCursor;
              if (next) setCursors((previous) => [...previous, next]);
            }}>Next page</button>
        </nav>
      )}
    </>
  );
}

function WorkspaceSection({ membership, section, onUnauthorized }: {
  membership: Membership; section: Section; onUnauthorized: () => void;
}) {
  const title = sections.find(([path]) => path === section)![1];
  const list = section in lists ? lists[section as keyof typeof lists] : null;
  return (
    <>
      <Heading>{title}</Heading>
      {(section === 'investigations' || section === 'change-reviews') && <CreateInvestigation key={section} member={membership} />}
      {section === 'evaluation-registry' && membership.role !== 'viewer' && <CreateEvaluationDraft tenant={membership.tenant_id} />}
      {list && <ResourceList key={section} tenant={membership.tenant_id} {...list}
        compare={section === 'change-reviews'} onUnauthorized={onUnauthorized} />}
      {section === 'settings' && <section className="panel">
        <h2>Workspace access</h2>
        <dl><dt>Workspace</dt><dd>{membership.tenant_name}</dd>
          <dt>Your role</dt><dd className="role">{membership.role}</dd></dl>
        <p>{membership.role === 'owner'
          ? 'Membership, source policy and model management are unavailable in this workspace.'
          : 'Workspace management requires the owner role.'}</p>
      </section>}
    </>
  );
}

function Workspace({ identity, onUnauthorized }: { identity: Identity; onUnauthorized: () => void }) {
  const { tenant, section, collection } = useParams();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const result = params.get('result');
  const selected = params.get('document') ?? undefined;
  const active = identity.memberships.find((member) => member.tenant_id === tenant);
  const activeSection = sections.find(([path]) => path === section)?.[0];

  if (!active || !activeSection || (collection && activeSection === 'settings')) {
    return (
      <>
        <Heading>Workspace unavailable</Heading>
        <p className="intro">Choose a workspace you have access to.</p>
        <ul className="record-list">
          {identity.memberships.map((member) => <li key={member.tenant_id}>
            <NavLink to={tenantPath(member.tenant_id)}>{member.tenant_name}</NavLink>
          </li>)}
        </ul>
      </>
    );
  }
  return (
    <div className="workspace">
      <aside className="rail">
        <label htmlFor="workspace">Workspace</label>
        <select id="workspace" value={tenant} onChange={(event) => navigate(tenantPath(event.target.value, activeSection))}>
          {identity.memberships.map((member) => (
            <option key={member.tenant_id} value={member.tenant_id}>{member.tenant_name}</option>
          ))}
        </select>
        <p className="role">{active.role}</p>
        <nav aria-label="Workspace">
          {sections.map(([path, label]) => <NavLink key={path} to={tenantPath(active.tenant_id, path)}>{label}</NavLink>)}
        </nav>
      </aside>
      <div className="workspace-content">
        <TenantScope key={`${identity.user.id}:${active.tenant_id}:${active.role}`}>
          {activeSection === 'collections' && collection
            ? <>
              <Heading>Collection</Heading>
              <NavLink to={tenantPath(active.tenant_id)}>All collections</NavLink>
              <CollectionDocuments key={collection} tenant={active.tenant_id} collection={collection}
                canWrite={active.role !== 'viewer'} onUnauthorized={onUnauthorized} />
              <CreateInvestigation key={collection} member={active} collection={collection} document={selected} />
            </>
            : activeSection === 'investigations' && collection
              ? <><Heading>Investigation</Heading><InvestigationScreen key={collection} member={active} identifier={collection} /></>
            : activeSection === 'investigations' && result
              ? <><Heading>Saved evidence</Heading><SavedResult key={result} member={active} identifier={result} /></>
            : activeSection === 'change-reviews' && collection
              ? <><Heading>Version comparison</Heading><ComparisonScreen key={collection} tenant={active.tenant_id} identifier={collection} /></>
            : activeSection === 'evaluation-registry' && collection
              ? <><Heading>Evaluation suite</Heading><EvaluationScreen key={collection} member={active}
                suite={collection} onUnauthorized={onUnauthorized} /></>
            : <WorkspaceSection membership={active} section={activeSection} onUnauthorized={onUnauthorized} />}
        </TenantScope>
      </div>
    </div>
  );
}

function TenantScope({ children }: { children: ReactNode }) {
  const [cache] = useState(createQueryClient);
  return <QueryClientProvider client={cache}>{children}</QueryClientProvider>;
}

function Shell() {
  const [cache] = useState(createQueryClient);
  return <QueryClientProvider client={cache}><SessionShell cache={cache} /></QueryClientProvider>;
}

function SessionShell({ cache }: { cache: QueryClient }) {
  const connection = useConnection();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [signingOut, setSigningOut] = useState(false);
  const [announcement, setAnnouncement] = useState('');
  const [logoutError, setLogoutError] = useState('');
  const previousIdentity = useRef(false);
  const session = useQuery({ queryKey: ['session'], queryFn: ({ signal }) => readSession(signal) });
  const identity = session.data;
  const { refetch } = session;
  const refreshSession = useCallback(() => { void refetch(); }, [refetch]);

  useEffect(() => {
    if (identity) previousIdentity.current = true;
    if (identity === null && previousIdentity.current) {
      previousIdentity.current = false;
      setAnnouncement('Your session ended. Sign in to continue.');
    }
  }, [identity]);

  async function logout() {
    if (signingOut) return;
    setSigningOut(true);
    setLogoutError('');
    try {
      await signOut();
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 401)) {
        await refetch();
        setLogoutError('Sign-out could not be confirmed. Check the connection and try again.');
        setSigningOut(false);
        return;
      }
    }
    await cache.cancelQueries({ queryKey: ['session'] });
    previousIdentity.current = false;
    cache.setQueryData(['session'], null);
    setSigningOut(false);
    setAnnouncement('You signed out.');
    navigate('/', { replace: true });
  }

  async function acceptSession(next: Identity) {
    await cache.cancelQueries({ queryKey: ['session'] });
    setAnnouncement('');
    setLogoutError('');
    cache.setQueryData(['session'], next);
    if (!pathname.startsWith('/workspaces/')) navigate('/', { replace: true });
  }

  return (
    <>
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="site-header">
        <div className="frame site-header-content">
          <NavLink className="brand" to="/">EvidenceOS</NavLink>
          <div className="header-actions">
            <NavLink to="/connection" className="connection-link">
              <span className={`status-dot ${connection.status}`} aria-hidden="true" />
              <span role="status">{connection.message.title}</span>
            </NavLink>
            {identity && !session.isError && <button type="button" className="secondary"
              disabled={signingOut} onClick={() => void logout()}>{signingOut ? 'Signing out…' : 'Sign out'}</button>}
          </div>
        </div>
      </header>
      <main id="main" tabIndex={-1} className="frame">
        {logoutError && <p className="notice" role="alert">{logoutError}</p>}
        <Routes>
          <Route path="/connection" element={<><Heading>Local foundation</Heading><Connection connection={connection} /></>} />
          <Route path="*" element={
            signingOut || session.isPending || (session.isError && session.isFetching) ? <><Heading>Session</Heading><p role="status">
              {signingOut ? 'Signing out…' : 'Checking your session…'}</p></>
              : session.isError ? <><Heading>Session unavailable</Heading>
                <Failure message="Your session could not be checked. Check the connection and try again." onRetry={refreshSession} /></>
              : !identity ? <SignIn onSignIn={(next) => void acceptSession(next)} announcement={announcement} />
              : !identity.memberships.length ? <><Heading>No active workspace</Heading>
                <p className="intro">Ask your workspace owner about membership.</p></>
              : <Routes>
                <Route path="/" element={<Navigate to={tenantPath(identity.memberships[0].tenant_id)} replace />} />
                <Route path="/workspaces/:tenant/:section" element={<Workspace identity={identity} onUnauthorized={refreshSession} />} />
                <Route path="/workspaces/:tenant/:section/:collection"
                  element={<Workspace identity={identity} onUnauthorized={refreshSession} />} />
                <Route path="*" element={<><Heading>Page unavailable</Heading>
                  <p className="intro"><NavLink to="/">Return to your workspace</NavLink></p></>} />
              </Routes>
          } />
        </Routes>
      </main>
    </>
  );
}

export function App() {
  return <BrowserRouter><Shell /></BrowserRouter>;
}

// Isolated component fixtures exercise the same routes with a mocked transport.
export function ComponentFixture({ path = '/' }: { path?: string }) {
  return <MemoryRouter initialEntries={[path]}><Shell /></MemoryRouter>;
}
