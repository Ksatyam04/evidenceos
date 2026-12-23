import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router';
import {
  ApiError, enableGenerator, listDocuments, readComparison, readDocument, readGenerator, readIndexJob, readIndexes,
  readInvestigation, readNoteProposal, readPage, readSavedQuery, sendResearch,
  type Comparison, type Investigation, type Membership, type SavedQuery, type SourceVersion,
} from './api';

const workspace = (tenant: string) => `/workspaces/${tenant}`;
const investigationPath = (tenant: string, id: string) => `${workspace(tenant)}/investigations/${id}`;
const reviewPath = (tenant: string, id: string) => `${workspace(tenant)}/change-reviews/${id}`;
const queryPath = (tenant: string, id: string) => `${workspace(tenant)}/investigations?result=${id}`;
const writeAllowed = (member: Membership) => member.role !== 'viewer';
const isUuid = (value: string) => /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(value);

function problem(error: unknown) {
  const code = error instanceof ApiError ? error.code : '';
  switch (code) {
    case 'index_scope_unavailable': return 'Build or select an index that covers every selected version.';
    case 'index_incomplete':
    case 'index_revision_unavailable': return 'This index revision is unavailable. Choose another revision or build a new one.';
    case 'index_size': return 'This selection exceeds the index limit. Choose fewer or smaller versions.';
    case 'model_unavailable': return 'Local model files or generation are unavailable.';
    case 'rate_limited': return 'Wait for the current evidence search to finish and try again.';
    case 'invalid_input': return 'Check the submitted fields and version selections.';
    case 'idempotency_expired': return 'The retry window expired. Reload and check the saved history before submitting again.';
    case 'write_denied': return 'An active owner or editor is required.';
    case 'investigation_archived': return 'This investigation is archived.';
    case 'proposal_expired': return 'This proposal expired. Request a new draft to confirm.';
    case 'confirmation_mismatch':
    case 'proposal_confirmed':
    case 'signing_key_unavailable': return 'Reload the proposal to check its current confirmation status.';
    case 'not_found': return 'This record or its source versions are unavailable.';
    default: return 'The request could not be completed. Check the connection and try again.';
  }
}

function LoadFailure({ error, retry }: { error: unknown; retry: () => void }) {
  const absent = error instanceof ApiError && [401, 403, 404].includes(error.status);
  return <div className="panel"><p role="alert">{problem(error)}</p>
    {!absent && <button type="button" className="secondary" onClick={retry}>Try again</button>}</div>;
}

function useResearchForm(tenant: string) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const attempt = useRef<{ payload: string; key: string } | null>(null);
  const busy = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  async function submit(path: string, body: Record<string, unknown>, done: (id: string, job: string | null) => void) {
    if (busy.current) return;
    busy.current = true;
    const payload = JSON.stringify([path, body]);
    if (attempt.current?.payload !== payload) attempt.current = { payload, key: crypto.randomUUID() };
    setPending(true);
    setError('');
    try {
      const result = await sendResearch(tenant, path, attempt.current.key, body);
      attempt.current = null;
      if (mounted.current) done(result.id, result.job);
    } catch (cause) {
      if (mounted.current) setError(problem(cause));
    } finally {
      busy.current = false;
      if (mounted.current) setPending(false);
    }
  }
  return { pending, error, submit };
}

function FormError({ error }: { error: string }) {
  const ref = useRef<HTMLParagraphElement>(null);
  useEffect(() => { if (error) ref.current?.focus(); }, [error]);
  return error && <p role="alert" tabIndex={-1} ref={ref}>{error}</p>;
}

export function CreateInvestigation({ member, collection, document }: {
  member: Membership; collection?: string; document?: string;
}) {
  const tenant = member.tenant_id;
  const navigate = useNavigate();
  const form = useResearchForm(tenant);
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  const collections = useQuery({ queryKey: [tenant, 'create-collection', cursor], enabled: open && !collection,
    queryFn: ({ signal }) => readPage(tenant, 'collection', cursor, signal) });
  if (!writeAllowed(member)) return null;
  if (!open) return <button type="button" onClick={() => setOpen(true)}>New investigation</button>;
  return <form className="panel research-form" aria-label="New investigation" onSubmit={(event) => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    void form.submit('/investigations', { title: String(fields.get('title')).trim(),
      collection_id: collection ?? fields.get('collection') }, (id) => {
      const suffix = document ? '?' + new URLSearchParams({ document }) : '';
      navigate(investigationPath(tenant, id) + suffix);
    });
  }}>
    <h2>New investigation</h2>
    <fieldset disabled={form.pending}>
      {!collection && <><label>Collection <select name="collection" required defaultValue="" key={cursor ?? 'first'}>
        <option value="" disabled>Choose a collection</option>
        {collections.data?.items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
        {collections.isPending && <p role="status">Loading collections…</p>}
        {collections.isError && <LoadFailure error={collections.error} retry={() => void collections.refetch()} />}
        {collections.data?.nextCursor && <button type="button" className="secondary"
          onClick={() => setCursor(collections.data.nextCursor)}>Next collections</button>}
        {cursor && <button type="button" className="secondary" onClick={() => setCursor(null)}>First collections</button>}</>}
      <label>Investigation title <input name="title" required maxLength={240} /></label>
      <FormError error={form.error} />
      <div className="research-actions"><button type="submit">{form.pending ? 'Creating…' : 'Create investigation'}</button>
        <button type="button" className="secondary" onClick={() => setOpen(false)}>Cancel</button></div>
    </fieldset>
  </form>;
}

export function InvestigationScreen({ member, identifier }: { member: Membership; identifier: string }) {
  const tenant = member.tenant_id;
  const [params] = useSearchParams();
  const comparing = params.get('mode') === 'compare';
  const preselected = params.get('document') ?? '';
  const saved = useQuery({ queryKey: [tenant, 'investigation', identifier],
    queryFn: ({ signal }) => readInvestigation(tenant, identifier, signal) });
  if (saved.isPending) return <p role="status">Loading investigation…</p>;
  if (saved.isError) return <LoadFailure error={saved.error} retry={() => void saved.refetch()} />;
  const investigation = saved.data;
  const path = investigationPath(tenant, identifier);
  const document = isUuid(preselected) ? preselected : '';
  return <div className="research-workspace">
    <header className="research-header">
      <h2>{investigation.title}</h2>
      {investigation.archived && <p>Archived investigation</p>}
      <nav className="research-actions" aria-label="Investigation views">
        <Link aria-current={!comparing ? 'page' : undefined} to={path + (document ? `?document=${document}` : '')}>Evidence search</Link>
        <Link aria-current={comparing ? 'page' : undefined} to={`${path}?mode=compare${document ? `&document=${document}` : ''}`}>Version comparisons</Link>
      </nav>
    </header>
    <div className="research-grid">
      <div className="research-stack">
        {writeAllowed(member) && !investigation.archived && <SourcePicker key={`${comparing}:${document}`}
          tenant={tenant} investigation={investigation} initial={document} comparing={comparing}
          owner={member.role === 'owner'} />}
        {!writeAllowed(member) && <p>Owners and editors can add to this investigation.</p>}
      </div>
      <section className="panel research-history" aria-label="Saved history">
        <h3>{comparing ? 'Recent comparisons' : 'Recent searches'}</h3>
        {comparing ? (investigation.comparisons.length ? <ul>{investigation.comparisons.map(item =>
          <li key={item.id}>{item.title ? <Link to={reviewPath(tenant, item.id)}>{item.title}</Link> : 'Source unavailable'}</li>)}</ul>
          : <p>No saved comparisons.</p>) : (investigation.queries.length ? <ul>{investigation.queries.map(item =>
          <li key={item.id}>{item.question ? <Link to={queryPath(tenant, item.id)}>{item.question}</Link> : 'Source or index unavailable'}</li>)}</ul>
          : <p>No saved searches.</p>)}
      </section>
    </div>
  </div>;
}

function SourcePicker({ tenant, investigation, initial, comparing, owner }: {
  tenant: string; investigation: Investigation; initial: string; comparing: boolean; owner: boolean;
}) {
  const collection = investigation.collection_id;
  const documentControl = useId();
  const [selected, setSelected] = useState(initial);
  const [cursor, setCursor] = useState('');
  const documents = useQuery({ queryKey: [tenant, collection, 'research-documents', cursor],
    queryFn: ({ signal }) => listDocuments(tenant, collection, cursor, signal) });
  const picked = useQuery({ queryKey: [tenant, collection, 'research-document', selected], enabled: !!selected,
    queryFn: ({ signal }) => readDocument(tenant, selected, signal) });
  const valid = picked.data?.collection_id === collection ? picked.data : undefined;
  const versions = valid?.versions.filter(version => version.status === 'ready') ?? [];
  return <section className="panel research-form" aria-label={comparing ? 'Compare versions' : 'Search source evidence'}>
    <h3>{comparing ? 'Compare two versions' : 'Search source evidence'}</h3>
    <p>{comparing ? 'Compare sections of the same document.' : 'Retrieval only. Results are source passages ranked by relevance.'}</p>
    {documents.isPending && <p role="status">Loading documents…</p>}
    {documents.isError && <LoadFailure error={documents.error} retry={() => void documents.refetch()} />}
    <label htmlFor={documentControl}>Document</label>
    <select id={documentControl} value={selected} onChange={event => setSelected(event.target.value)}>
      <option value="">Choose a document</option>
      {selected && !documents.data?.items.some(item => item.id === selected) &&
        <option value={selected}>{valid?.title ?? 'Selected document'}</option>}
      {documents.data?.items.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
    </select>
    <div className="research-actions">
      {documents.data?.nextCursor && <button type="button" className="secondary"
        onClick={() => setCursor(documents.data.nextCursor!)}>Next documents</button>}
      {cursor && <button type="button" className="secondary" onClick={() => setCursor('')}>First documents</button>}
    </div>
    {selected && picked.isPending && <p role="status">Loading versions…</p>}
    {picked.isError && <LoadFailure error={picked.error} retry={() => void picked.refetch()} />}
    {picked.data && !valid && <p role="alert">This document is unavailable in the investigation’s collection.</p>}
    {valid && versions.length < (comparing ? 2 : 1) && <p>{comparing ? 'Two ready versions are required.' : 'No versions are ready yet.'}</p>}
    {valid && (comparing ? versions.length >= 2 &&
      <ComparisonComposer key={selected} tenant={tenant} investigation={investigation.id} versions={versions} />
      : versions.length > 0 && <QuestionComposer key={selected} tenant={tenant} owner={owner} investigation={investigation.id}
        collection={collection} versions={versions} />)}
  </section>;
}

type VersionChoice = { id: string; label: string };

function QuestionComposer({ tenant, collection, investigation, versions, owner }: {
  tenant: string; collection: string; investigation: string; versions: VersionChoice[]; owner: boolean;
}) {
  const navigate = useNavigate();
  const form = useResearchForm(tenant);
  const build = useResearchForm(tenant);
  const [selected, setSelected] = useState([versions[0].id]);
  const [question, setQuestion] = useState('');
  const [method, setMethod] = useState('rrf');
  const [mode, setMode] = useState<'retrieval' | 'generation'>('retrieval');
  const [tools, setTools] = useState(false);
  const [activating, setActivating] = useState(false);
  const [activationError, setActivationError] = useState('');
  const generator = useQuery({ queryKey: [tenant, collection, 'active-generator'],
    queryFn: ({ signal }) => readGenerator(tenant, collection, signal) });
  const canGenerate = generator.data?.active && generator.data.runtimeReady;
  async function activate() {
    setActivating(true);
    setActivationError('');
    try {
      await enableGenerator(tenant, collection);
      await generator.refetch();
    } catch (cause) {
      setActivationError(problem(cause));
    } finally {
      setActivating(false);
    }
  }
  const [index, setIndex] = useState('');
  const [job, setJob] = useState<{ id: string; revision: string } | null>(null);
  const indexes = useQuery({ queryKey: [tenant, collection, 'indexes'],
    queryFn: ({ signal }) => readIndexes(tenant, collection, signal) });
  const progress = useQuery({ queryKey: [tenant, 'index-build', job?.id], enabled: !!job,
    queryFn: ({ signal }) => readIndexJob(tenant, job!.id, signal),
    refetchInterval: (query) => !query.state.error && (!query.state.data ||
      ['queued', 'running'].includes(query.state.data.status)) ? 1000 : false });
  const indexed = progress.data?.status === 'succeeded';
  const completedIndex = useQuery({ queryKey: [tenant, collection, 'built-index', job?.revision],
    enabled: indexed && !!job,
    queryFn: ({ signal }) => readIndexes(tenant, collection, signal, job!.revision) });
  const recent = indexes.isError ? [] : indexes.data?.items ?? [];
  const built = indexed && !completedIndex.isError ? completedIndex.data?.items[0] : undefined;
  const candidates = built ? [built, ...recent.filter(item => item.id !== built.id)] : recent;
  const covering = candidates.filter(item => selected.length > 0 &&
    selected.every(version => item.document_version_ids.includes(version)));
  const preferred = covering.find(item => item.id === (index || built?.id)) ??
    covering.find(item => item.state === 'active') ?? covering[0];
  const checkingBuild = indexed && completedIndex.isPending;
  const building = !!job && !progress.isError && (progress.isPending ||
    ['queued', 'running'].includes(progress.data?.status ?? '') || checkingBuild);
  return <form className="research-form" aria-label="Save an evidence search" onSubmit={(event) => {
    event.preventDefault();
    if (!preferred || selected.length > 40 || (mode === 'generation' && !canGenerate)) return;
    void form.submit(`/investigations/${investigation}/queries`, {
      question: question.trim(), mode, document_version_ids: [...selected].sort(),
      tools_enabled: mode === 'generation' && tools,
      retriever: method, index_revision_id: preferred.id,
    }, id => navigate(queryPath(tenant, id)));
  }}>
    <fieldset disabled={form.pending || build.pending} className="research-form">
      <fieldset className="version-checks"><legend>Versions to search</legend>
        {versions.map(version => <label key={version.id}>
          <input type="checkbox" checked={selected.includes(version.id)} onChange={(event) => setSelected(
            event.target.checked ? [...selected, version.id] : selected.filter(id => id !== version.id))} />{version.label}
        </label>)}
      </fieldset>
      <label>Question <textarea value={question} onChange={event => setQuestion(event.target.value)}
        required maxLength={2000} rows={3} /></label>
      <label>Retrieval method <select value={method} onChange={event => setMethod(event.target.value)}>
        <option value="rrf">Hybrid (RRF)</option><option value="bm25">Keyword (BM25)</option><option value="dense">Semantic (MiniLM)</option>
      </select></label>
      {(canGenerate || mode === 'generation') && <label>Result type <select value={mode}
        onChange={event => setMode(event.target.value === 'generation' ? 'generation' : 'retrieval')}>
        <option value="retrieval">Source passages</option>
        <option value="generation" disabled={!canGenerate}>Local cited answer</option>
      </select></label>}
      {mode === 'generation' && <label className="research-check"><input type="checkbox" checked={tools}
        onChange={event => setTools(event.target.checked)} /> Allow up to three research tool calls</label>}
      {mode === 'generation' && !canGenerate && <p role="status">Local generation is unavailable.</p>}
      {owner && generator.data?.runtimeReady && !generator.data.active &&
        <button type="button" className="secondary" disabled={activating}
          onClick={() => void activate()}>{activating ? 'Enabling…' : 'Enable local generator for this collection'}</button>}
      <FormError error={activationError} />
      {covering.length > 0 && <label>Index revision <select value={preferred?.id ?? ''} onChange={event => setIndex(event.target.value)}>
        {covering.map(item => <option key={item.id} value={item.id}>{item.state} · {item.id.slice(0, 8)}</option>)}
      </select></label>}
      {indexes.isError && <LoadFailure error={indexes.error} retry={() => void indexes.refetch()} />}
      {indexes.isPending && <p role="status">Checking available indexes…</p>}
      {!!indexes.data && !indexes.isError && selected.length > 0 && !preferred && !building &&
        <p>No listed index covers the selected versions.</p>}
      {selected.length > 40 && <p role="alert">Select up to 40 versions.</p>}
      <div className="research-actions">
        <button type="submit" disabled={!preferred || selected.length > 40 || !question.trim() ||
          (mode === 'generation' && !canGenerate)}>
          {mode === 'generation' ? (form.pending ? 'Generating and saving…' : 'Generate cited answer')
            : (form.pending ? 'Retrieving and saving…' : 'Save evidence search')}</button>
        <button type="button" className="secondary" disabled={!indexes.data || indexes.isError || building ||
          selected.length === 0 || selected.length > 40} onClick={() => {
          if (!indexes.data) return;
          void build.submit(`/collections/${collection}/indexes`, { document_version_ids: [...selected].sort(),
            embedding_model_id: indexes.data.embedding_model_id, chunker_revision: indexes.data.chunker_revision },
          (revision, id) => { if (id) { setIndex(''); setJob({ id, revision }); } });
        }}>{build.pending ? 'Queuing index…' : 'Build index for selected versions'}</button>
      </div>
      {job && <div role="status">{checkingBuild ? 'Checking the completed index…'
        : building ? `Index build ${progress.data?.status ?? 'queued'}.`
        : built ? 'Index ready.'
        : indexed && completedIndex.isSuccess ? 'The completed index is unavailable.'
        : !indexed && progress.data ? 'Index build failed. Check the local model files and retry.' : ''}</div>}
      {progress.isError && <LoadFailure error={progress.error} retry={() => void progress.refetch()} />}
      {indexed && completedIndex.isError && <LoadFailure error={completedIndex.error}
        retry={() => void completedIndex.refetch()} />}
      <FormError error={build.error || form.error} />
    </fieldset>
  </form>;
}

function ComparisonComposer({ tenant, investigation, versions }: {
  tenant: string; investigation: string; versions: VersionChoice[];
}) {
  const form = useResearchForm(tenant);
  const navigate = useNavigate();
  const [before, setBefore] = useState(versions[1].id);
  const [after, setAfter] = useState(versions[0].id);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (before === after) return;
    void form.submit(`/investigations/${investigation}/comparisons`, {
      from_version_id: before, to_version_id: after, mode: 'retrieval',
    }, id => navigate(reviewPath(tenant, id)));
  }
  const options = versions.map(item => <option key={item.id} value={item.id}>{item.label}</option>);
  return <form onSubmit={submit} aria-label="Save a version comparison">
    <fieldset disabled={form.pending} className="research-form">
      <label>Before version <select value={before} onChange={event => setBefore(event.target.value)}>{options}</select></label>
      <label>After version <select value={after} onChange={event => setAfter(event.target.value)}>{options}</select></label>
      {before === after && <p>Choose two different versions.</p>}
      <FormError error={form.error} />
      <button type="submit" disabled={before === after}>{form.pending ? 'Comparing…' : 'Save version comparison'}</button>
    </fieldset>
  </form>;
}

export function passagePath(tenant: string, collection: string, document: string, version: string, section?: string) {
  const params = new URLSearchParams({ document, version });
  if (section) params.set('passage', section);
  return `${workspace(tenant)}/collections/${collection}?${params}`;
}

const ratings = [['supported', 'Supported'], ['unsupported', 'Unsupported'], ['wrong_version', 'Wrong version'],
  ['missing_evidence', 'Missing evidence'], ['unsafe', 'Unsafe']] as const;

const toolLabels: Record<string, string> = {
  search_sections: 'Search passages', fetch_section: 'Fetch stored passage',
  compare_versions: 'Compare selected versions', propose_change_note: 'Propose draft note',
};
const decisionLabels: Record<string, string> = {
  allowed: 'Ran', rejected: 'Rejected', awaiting_confirmation: 'Awaiting editor confirmation',
};

function CitedSections({ tenant, result, ids }: { tenant: string; result: SavedQuery; ids: string[] }) {
  const hits = [...new Map(result.evidence.filter(hit => ids.includes(hit.section_id))
    .map(hit => [hit.section_id, hit])).values()];
  return <ul>{hits.map(hit => <li key={hit.section_id}>
    <Link to={passagePath(tenant, result.collection_id, hit.document_id, hit.document_version_id, hit.section_id)}>
      {hit.heading || hit.anchor} · {hit.label}
    </Link>
  </li>)}</ul>;
}

function DraftReview({ tenant, result, identifier }: { tenant: string; result: SavedQuery; identifier: string }) {
  const [review, setReview] = useState(false);
  const [reviewedHash, setReviewedHash] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const form = useResearchForm(tenant);
  const proposal = useQuery({ queryKey: [tenant, 'note-proposal', identifier, result.id], enabled: review,
    gcTime: 0, retry: false,
    queryFn: ({ signal }) => readNoteProposal(tenant, identifier, result.id, signal) });
  const item = proposal.data;
  const agreed = item !== undefined && reviewedHash === item.content_sha256;
  return <section className="panel research-stack draft-review" aria-label="Draft note proposal">
    <h3>Draft note proposal</h3>
    {!review && <button type="button" className="secondary" onClick={() => setReview(true)}>Review exact draft</button>}
    {review && proposal.isPending && <p role="status">Loading proposal…</p>}
    {proposal.isError && <LoadFailure error={proposal.error} retry={() => void proposal.refetch()} />}
    {!proposal.isError && item && <>
      <h4>{item.payload.title}</h4>
      <blockquote>{item.payload.observed_change}</blockquote>
      <h4>Verification steps</h4>
      <ol>{item.payload.verification_steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
      {item.payload.limitations && <p>{item.payload.limitations}</p>}
      <CitedSections tenant={tenant} result={result} ids={item.payload.section_ids} />
      <details><summary>Exact proposal identity</summary><p>SHA-256 {item.content_sha256}</p>
        <p>Expires <time dateTime={item.expires_at}>{new Date(item.expires_at).toLocaleString()}</time></p>
      </details>
      {saved || item.status === 'confirmed' ? <p role="status">Draft note saved.</p>
        : item.status !== 'pending' ? <p role="status">Proposal {item.status}.</p>
          : !result.archived && <form onSubmit={event => {
            event.preventDefault();
            if (!agreed) return;
            void form.submit(`/note-proposals/${identifier}/confirm`, {
              user_confirmed: true, content_sha256: item.content_sha256, confirmation_token: item.confirmation_token,
            }, () => setSaved(true));
          }}>
            <fieldset className="research-form" disabled={form.pending}>
              <label className="research-check"><input type="checkbox" checked={agreed}
                onChange={event => setReviewedHash(event.target.checked ? item.content_sha256 : null)} />
                I reviewed this exact proposal.</label>
              <button type="submit" disabled={!agreed}>{form.pending ? 'Confirming…' : 'Confirm and save draft'}</button>
              <FormError error={form.error} />
            </fieldset>
          </form>}
    </>}
  </section>;
}

export function SavedResult({ member, identifier }: { member: Membership; identifier: string }) {
  const tenant = member.tenant_id;
  const form = useResearchForm(tenant);
  const [rating, setRating] = useState('unsupported');
  const [comment, setComment] = useState('');
  const [saved, setSaved] = useState(false);
  const query = useQuery({ queryKey: [tenant, 'result', identifier], queryFn: ({ signal }) => readSavedQuery(tenant, identifier, signal) });
  if (query.isPending) return <p role="status">Loading saved evidence…</p>;
  if (query.isError) return <LoadFailure error={query.error} retry={() => void query.refetch()} />;
  const result = query.data;
  return <div className="research-workspace">
    <Link to={investigationPath(tenant, result.investigation_id)}>Back to investigation</Link>
    <h2>{result.question}</h2>
    <p>{result.mode === 'generation' ? 'Local generation' : 'Retrieval only'} · {result.provenance.method.toUpperCase()}</p>
    <div className="research-grid">
      <section className="research-stack" aria-label="Cited evidence">
        {result.mode === 'generation' && <article className="panel citation">
          <h3>Cited answer</h3>
          {result.disposition === 'abstained' && <p>The model found insufficient evidence in the selected passages.</p>}
          {result.disposition === 'failed' && <p>The model did not return a valid cited answer.</p>}
          {result.claims.map(claim => <div key={claim.text}><blockquote>{claim.text}</blockquote>
            <CitedSections tenant={tenant} result={result} ids={claim.section_ids} /></div>)}
          {result.tool_calls.length > 0 && <details><summary>Research tool calls</summary><ol>
            {result.tool_calls.map(call => <li key={call.ordinal}>
              {toolLabels[call.tool]} · {decisionLabels[call.decision]}
            </li>)}
          </ol></details>}
        </article>}
        {writeAllowed(member) && result.proposal_id && <DraftReview key={result.proposal_id}
          tenant={tenant} result={result} identifier={result.proposal_id} />}
        <h3>Source passages</h3>
        {result.evidence.length === 0 && <p>No matching passages in the selected versions.</p>}
        {result.evidence.map(hit => <article className="panel citation" key={hit.chunk_id}>
          <p className="citation-source">{hit.title} · {hit.label}</p>
          <h4>{hit.heading || hit.anchor}</h4>
          <blockquote>{hit.passage}</blockquote>
          <Link to={passagePath(tenant, result.collection_id, hit.document_id, hit.document_version_id, hit.section_id)}>
            Open cited passage<span className="sr-only"> for {hit.heading || hit.anchor} in {hit.label}</span></Link>
          <details><summary>Citation provenance</summary><p>Anchor {hit.anchor}</p><p>SHA-256 {hit.source_sha256}</p></details>
        </article>)}
      </section>
      <aside className="panel research-history" aria-label="Evidence scope and feedback">
        <h3>Versions searched</h3>
        <ul>{result.versions.map(item => <li key={item.id}>{item.title} · {item.label}</li>)}</ul>
        <details><summary>Retrieval provenance</summary>
          <p>Index {result.provenance.index_revision_id}</p><p>Manifest SHA-256 {result.provenance.manifest_sha256}</p>
          <p>Embedding revision {result.provenance.model.revision}</p><p>Tokenizer {result.provenance.model.tokenizer_revision}</p>
        </details>
        {result.provenance.generator && <details><summary>Generation provenance</summary>
          <p>{result.provenance.generator.name}</p><p>Model revision {result.provenance.generator.revision}</p>
          <p>Runtime {result.provenance.generator.runtime_revision}</p><p>Prompt {result.provenance.prompt_revision}</p>
        </details>}
        {writeAllowed(member) && !result.archived && <form className="research-form" aria-label="Private feedback" onSubmit={(event) => {
          event.preventDefault();
          setSaved(false);
          void form.submit(`/queries/${identifier}/feedback`, { rating, comment }, () => {
            setSaved(true); setComment(''); void query.refetch();
          });
        }}>
          <h3>Private feedback</h3>
          {result.my_feedback && <p>Latest rating {ratings.find(([value]) => value === result.my_feedback?.rating)?.[1]}</p>}
          <fieldset disabled={form.pending} className="research-form">
            <label>Rating <select value={rating} onChange={event => setRating(event.target.value)}>
              {ratings.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <label>Comment (optional) <textarea rows={3} maxLength={4000} value={comment}
              onChange={event => setComment(event.target.value)} /></label>
            <FormError error={form.error} />
            <button type="submit">{form.pending ? 'Saving feedback…' : 'Save feedback'}</button>
          </fieldset>
          {saved && <p role="status">Feedback saved.</p>}
        </form>}
      </aside>
    </div>
  </div>;
}

export function ComparisonScreen({ tenant, identifier }: { tenant: string; identifier: string }) {
  const query = useQuery({ queryKey: [tenant, 'comparison', identifier], queryFn: ({ signal }) => readComparison(tenant, identifier, signal) });
  if (query.isPending) return <p role="status">Loading comparison…</p>;
  if (query.isError) return <LoadFailure error={query.error} retry={() => void query.refetch()} />;
  const report = query.data;
  function entry(side: string, version: SourceVersion, passage: Comparison['changes'][number]['before']) {
    return <div className="comparison-passage">
      <h4>{side} · {version.label}</h4>
      {passage ? <><p className="citation-source">{passage.heading || passage.anchor}</p>
        <blockquote>{passage.excerpt}{passage.excerpt_truncated ? '…' : ''}</blockquote>
        <Link to={passagePath(tenant, report.collection_id, version.document_id, version.id, passage.section_id)}>
          Open {side.toLowerCase()} passage<span className="sr-only"> for {passage.heading || passage.anchor}</span></Link></>
        : <p>No aligned passage in this version.</p>}
    </div>;
  }
  return <div className="research-workspace">
    <Link to={`${investigationPath(tenant, report.investigation_id)}?mode=compare`}>Back to comparison history</Link>
    <h2>{report.from_version.title}</h2>
    <p>{report.from_version.label} → {report.to_version.label} · {report.change_count} section changes</p>
    <p>Sections align by source anchor or a unique matching heading. Review the linked passages before acting on a change.</p>
    <details><summary>Comparison provenance</summary><p>Alignment {report.revision}</p>
      <p>{report.from_version.label} SHA-256 {report.from_version.source_sha256}</p>
      <p>{report.to_version.label} SHA-256 {report.to_version.source_sha256}</p></details>
    {report.change_count === 0 && <p>No section changes detected.</p>}
    {report.change_count > report.changes.length && <p>Showing {report.changes.length} of {report.change_count} section changes.</p>}
    <ol className="research-stack comparison-list">{report.changes.map(change =>
      <li className="panel" key={change.before?.section_id ?? change.after?.section_id}>
        <h3 className="change-kind">{change.kind}</h3>
        <div className="comparison-pair">{entry('Before', report.from_version, change.before)}
          {entry('After', report.to_version, change.after)}</div>
      </li>)}</ol>
  </div>;
}
