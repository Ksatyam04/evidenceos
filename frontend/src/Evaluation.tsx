import { useId, useRef, useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router';
import { ApiError, readEvaluationSuite, readSource, writeEvaluation, type EvaluationItem, type Membership } from './api';
import { passagePath } from './Research';

function registry(tenant: string) {
  return `/workspaces/${tenant}/evaluation-registry`;
}

const errors: Record<string, string> = {
  invalid_input: 'Check the required fields and source IDs.',
  owner_required: 'An active workspace owner must freeze the suite.',
  item_changed: 'This item changed. Reload it before reviewing the new revision.',
  manifest_changed: 'The draft manifest changed. Reload the suite before confirming it.',
  source_scope_unavailable: 'A source or supporting passage is unavailable in this collection.',
  canonical_family_conflict: 'The question and family already resolve to different groups. Check the alias and family ID.',
  invalid_split: 'Check the suite’s split counts before freezing it.',
  reviews_required: 'Every current item revision needs approval.',
  historical_exposure_required: 'Each historical item needs a recorded final exposure.',
  family_split_conflict: 'Keep related questions in the same split and remove duplicates.',
  suite_frozen: 'The suite is frozen. Reload to see its current state.',
  not_found: 'This evaluation suite is unavailable.',
  connection_failed: 'Could not reach EvidenceOS. Try again to check whether the request succeeded.',
  timeout: 'The request timed out. Try again to check whether it succeeded.',
};

function useAction() {
  const attempt = useRef<{ request: string; key: string } | null>(null);
  const inFlight = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  async function run(request: string, call: (key: string) => Promise<void>) {
    if (inFlight.current) return;
    if (attempt.current?.request !== request) attempt.current = { request, key: crypto.randomUUID() };
    inFlight.current = true;
    setPending(true);
    setError('');
    try {
      await call(attempt.current.key);
      attempt.current = null;
    } catch (failure) {
      setError(failure instanceof ApiError
        ? errors[failure.code] ?? 'The request failed. Check your session and try again.'
        : 'Enter a valid JSON object.');
    } finally {
      setPending(false);
      inFlight.current = false;
    }
  }
  return { run, pending, error };
}

function jsonObject(text: string): Record<string, unknown> {
  const value: unknown = JSON.parse(text);
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new TypeError();
  return value as Record<string, unknown>;
}

export function CreateEvaluationDraft({ tenant }: { tenant: string }) {
  const action = useAction();
  const navigate = useNavigate();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = String(new FormData(event.currentTarget).get('suite'));
    void action.run(value, async key => {
      const draft = await writeEvaluation(tenant, undefined, '', key, jsonObject(value));
      navigate(`${registry(tenant)}/${draft.id}`);
    });
  }
  return <details className="panel">
    <summary>Import evaluation draft</summary>
    <form className="research-form" onSubmit={submit}>
      <label>Draft suite JSON
        <textarea name="suite" rows={6} required disabled={action.pending} spellCheck={false} />
      </label>
      {action.error && <p role="alert">{action.error}</p>}
      <button disabled={action.pending}>Create draft</button>
    </form>
  </details>;
}

function EvaluationSource({ tenant, collection, version, support }: {
  tenant: string; collection: string; version: string; support: string[];
}) {
  const [open, setOpen] = useState(false);
  const source = useQuery({ queryKey: [tenant, 'evaluation-source', version], enabled: open,
    queryFn: ({ signal }) => readSource(tenant, version, signal) });
  const data = source.isError ? undefined : source.data;
  return <div>
    <button className="secondary" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
      {data ? `Source ${data.label}` : `Source ${version}`}
    </button>
    {open && source.isFetching && <p role="status">Loading source…</p>}
    {open && source.isError && <div>
      <p role="alert">This source version is unavailable.</p>
      <button type="button" onClick={() => void source.refetch()}>Retry source</button>
    </div>}
    {open && data && <>
      <p><Link to={passagePath(tenant, collection, data.document_id, version)}>Read full version</Link></p>
      {data.sections.filter(section => support.includes(section.id)).map(section =>
        <section key={section.id} className="comparison-passage">
          <h3>{section.heading || 'Passage'}</h3>
          <p className="source-notice">Proposed supporting passage</p>
          <blockquote>{section.content}</blockquote>
          <Link to={passagePath(tenant, collection, data.document_id, version, section.id)}>Open exact passage</Link>
        </section>)}
    </>}
  </div>;
}

function ItemReview({ tenant, collection, suite, item, canReview, reload }: {
  tenant: string; collection: string; suite: string; item: EvaluationItem; canReview: boolean;
  reload: () => Promise<unknown>;
}) {
  const action = useAction();
  const [message, setMessage] = useState('');
  const decisionId = useId();
  const itemPath = `/items/${item.id}`;
  const labels = item.labels;
  const { family_id, split, question } = item;

  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const body = { item_sha256: item.item_sha256, decision: fields.get('decision'),
      human_review_confirmed: fields.get('confirmed') === 'yes',
      comment: fields.get('comment'), canonical_item_id: fields.get('alias') || undefined };
    void action.run(JSON.stringify(body), async key => {
      await writeEvaluation(tenant, suite, `${itemPath}/reviews`, key, body);
      form.reset();
      setMessage('Review recorded.');
      await reload();
    });
  }

  function revise(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = String(new FormData(event.currentTarget).get('item'));
    void action.run(value, async key => {
      await writeEvaluation(tenant, suite, itemPath, key, jsonObject(value), item.item_sha256);
      await reload();
    });
  }

  return <section className="panel research-workspace">
    <h2>{question}</h2>
    <p>{split} · {family_id} · Revision {item.revision}</p>
    <p>{item.decision === 'approve' ? 'Approved' : item.decision === 'reject' ? 'Rejected' : 'Awaiting review'}
      {item.reviewed_at && <> · <time dateTime={item.reviewed_at}>{new Date(item.reviewed_at).toLocaleString()}</time></>}</p>
    {canReview && item.decision === 'approve' && <p>Approved item ID <code>{item.id}</code></p>}
    {item.review_comment && <p>{item.review_comment}</p>}
    {'answerable' in labels ? <>
      <h3>{labels.answerable ? 'Proposed answerable' : 'Proposed abstention'}</h3>
      {labels.supported_claims.length > 0 && <ul>{labels.supported_claims.map((claim, index) =>
        <li key={index}>{claim}</li>)}</ul>}
      {labels.document_version_ids.map(version => <EvaluationSource key={version} tenant={tenant}
        collection={collection} version={version} support={labels.section_ids} />)}
    </> : <p>{labels.category} · {labels.expected_policy_outcome}</p>}
    {message && <p role="status">{message}</p>}
    {action.error && <p role="alert">{action.error}</p>}
    {canReview && <>
      <form className="research-form" onSubmit={review}>
        <fieldset disabled={action.pending}>
          <label htmlFor={decisionId}>Decision</label>
          <select id={decisionId} name="decision" required defaultValue="">
            <option value="" disabled>Choose a decision</option><option value="approve">Approve</option>
            <option value="reject">Reject</option>
          </select>
          <label>Review comment <textarea name="comment" maxLength={2000} rows={2} /></label>
          <label>Related approved item ID (optional) <input name="alias" spellCheck={false} /></label>
          <div className="version-checks"><label><input type="checkbox" name="confirmed" value="yes" required />
            I reviewed this exact revision, its evidence and related question families.</label></div>
          <button>Record review</button>
        </fieldset>
      </form>
      <details>
        <summary>Edit draft item</summary>
        <form className="research-form" onSubmit={revise}>
          {item.decision === 'approve' && <p>A new revision requires another review.</p>}
          <label>Item JSON <textarea name="item" rows={8} required disabled={action.pending}
            defaultValue={JSON.stringify({ family_id, split, question, labels }, null, 2)} /></label>
          <button disabled={action.pending}>Save new revision</button>
        </form>
      </details>
    </>}
  </section>;
}

function Freeze({ tenant, suite, digest, reload }: { tenant: string; suite: string; digest: string;
  reload: () => Promise<unknown> }) {
  const action = useAction();
  const [status, setStatus] = useState('');
  const disclosureId = useId();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const body = { manifest_sha256: digest, disclosure: { status: form.get('status'), notes: form.get('notes') } };
    void action.run(JSON.stringify(body), async key => {
      await writeEvaluation(tenant, suite, '/freeze', key, body);
      await reload();
    });
  }
  return <details>
    <summary>Freeze reviewed suite</summary>
    <form className="research-form" onSubmit={submit}>
      <fieldset disabled={action.pending}>
        <label htmlFor={disclosureId}>Exposure from selection or error analysis</label>
        <select id={disclosureId} name="status" required value={status} onChange={event => setStatus(event.target.value)}>
          <option value="" disabled>Choose a disclosure</option>
          <option value="none_declared">None declared</option><option value="known">Known</option>
          <option value="uncertain">Uncertain</option>
        </select>
        <label>Disclosure and reviewer overlap
          <textarea name="notes" required={status === 'known' || status === 'uncertain'} maxLength={2000} rows={2} />
        </label>
        <div className="version-checks"><label><input type="checkbox" required />
          Freeze this manifest and seal final items.</label></div>
        {action.error && <p role="alert">{action.error}</p>}
        <button>Freeze suite</button>
      </fieldset>
    </form>
  </details>;
}

export function EvaluationScreen({ member, suite, onUnauthorized }: {
  member: Membership; suite: string; onUnauthorized: () => void;
}) {
  const tenant = member.tenant_id;
  const [selected, setSelected] = useState('');
  const questionId = useId();
  const detail = useQuery({ queryKey: [tenant, 'evaluation-suite', suite],
    queryFn: ({ signal }) => readEvaluationSuite(tenant, suite, signal) });
  const data = detail.data;
  const item = data?.items.find(value => value.id === selected);
  return <div className="research-stack">
    <Link to={registry(tenant)}>All evaluation suites</Link>
    {detail.isPending && <p role="status">Loading suite…</p>}
    {detail.isError && <section className="panel"><p role="alert">This suite could not be loaded.</p>
      <button onClick={() => { onUnauthorized(); void detail.refetch(); }}>Reload suite</button></section>}
    {data && !detail.isError && <>
      <section className="panel research-workspace">
        <h2>{data.name}</h2>
        <p>{data.status === 'draft' ? 'Draft' : 'Frozen · Final items sealed'} · {data.counts.approved} of {data.counts.total} approved</p>
        <dl>
          <dt>Development</dt><dd>{data.counts.development}</dd><dt>Final</dt><dd>{data.counts.final}</dd>
          {data.counts.historical > 0 && <><dt>Historical</dt><dd>{data.counts.historical}</dd></>}
          {data.counts.adversarial > 0 && <><dt>Adversarial</dt><dd>{data.counts.adversarial}</dd></>}
          {(data.manifest_sha256 ?? data.draft_manifest_sha256) && <><dt>Manifest SHA-256</dt>
            <dd><code>{data.manifest_sha256 ?? data.draft_manifest_sha256}</code></dd></>}
        </dl>
        {member.role === 'owner' && data.draft_manifest_sha256 && data.counts.total > 0 &&
          data.counts.total === data.counts.approved && <Freeze key={data.draft_manifest_sha256} tenant={tenant}
            suite={suite} digest={data.draft_manifest_sha256} reload={detail.refetch} />}
        {data.status === 'draft' && member.role === 'viewer' && <p>Draft questions are available to reviewers.</p>}
        {data.items.length > 0 && <div className="research-form">
          <label htmlFor={questionId}>Question</label>
          <select id={questionId} value={item?.id ?? ''} onChange={event => setSelected(event.target.value)}>
            <option value="">Choose a question</option>
            {data.items.map(value => <option key={value.id} value={value.id}>{value.split} · {value.question}</option>)}
          </select>
        </div>}
      </section>
      {item && <ItemReview key={item.item_sha256} tenant={tenant} collection={data.collection_id} suite={suite} item={item}
        canReview={data.status === 'draft' && member.role !== 'viewer'} reload={detail.refetch} />}
    </>}
  </div>;
}
