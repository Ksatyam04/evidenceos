import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'react-router';
import {
  ApiError, cancelIngestion, eventUrl, listDocuments, readDocument, readSource, sendUpload, type DocumentVersion,
} from './api';

const phases: Record<string, string> = {
  queued: 'Queued', parsing: 'Parsing', chunking: 'Chunking', publishing: 'Saving sections',
  ready: 'Ready to read', cancelled: 'Cancelled', failed: 'Failed',
};
const errors: Record<string, string> = {
  unsafe_filename: 'Choose a plain filename without paths or reserved characters.',
  unsupported_type: 'Choose an HTML, Markdown or plain text file.',
  upload_size: 'Choose a nonempty file no larger than 10 MiB.',
  rights_required: 'Declare processing rights and include a source notice.',
  duplicate_version: 'Choose a version label that has not been used.',
  stale_parent: 'A newer version exists. Check its label before submitting again.',
  uploads_disabled: 'This collection disables uploads.',
  invalid_encoding: 'Save the file as UTF-8 and upload a new version.',
  empty_content: 'The file contains no readable text.',
  binary_content: 'The uploaded file contains binary data. Choose a text file.',
  parser_timeout: 'Parsing exceeded the time limit. Try a smaller file.',
  scope_unavailable: 'The source or uploader’s workspace access became unavailable.',
  lease_exhausted: 'The worker stopped before finishing. Submit a new version when it is available.',
  cancelled: 'Processing was cancelled.',
};

function errorMessage(error: unknown) {
  if (error instanceof ApiError) {
    if (errors[error.code]) return errors[error.code];
    if ([401, 403, 404].includes(error.status)) return 'This action is unavailable with your current workspace access.';
    if (error.status === 409) return 'This request conflicts with a previous upload. Check the document and try again.';
    if (error.status === 422) return 'Check the upload fields and try again.';
  }
  return 'The action could not be confirmed. Check the connection and retry.';
}

function UploadPanel({ tenant, collection, document, version, onSaved, reload }: {
  tenant: string; collection: string; document?: string; version?: DocumentVersion;
  onSaved: (documentId: string, versionId: string) => void; reload: () => void;
}) {
  const attempt = useRef<{ key: string; data: FormData } | null>(null);
  const submitting = useRef(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState('');
  const [fileDetails, setFileDetails] = useState('');

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return;
    setProblem('');
    const form = event.currentTarget;
    const data = new FormData(form);
    const file = data.get('file');
    if (!(file instanceof File) || !file.size || file.size > 10 * 1024 * 1024) {
      setProblem(errors.upload_size);
      return;
    }
    if (!/\.(?:html?|md|markdown|txt)$/i.test(file.name)) {
      setProblem(errors.unsupported_type);
      return;
    }
    if (version) data.set('expected_parent_version_id', version.id);
    submitting.current = true;
    setPending(true);
    attempt.current ??= { key: crypto.randomUUID(), data };
    try {
      const receipt = await sendUpload(tenant, collection, document, attempt.current.key, attempt.current.data);
      attempt.current = null;
      form.reset();
      setFileDetails('');
      onSaved(receipt.document_id, receipt.resource_id);
    } catch (error) {
      setProblem(errorMessage(error));
      if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408) {
        attempt.current = null;
      }
      if (error instanceof ApiError && error.code === 'stale_parent') reload();
    } finally {
      submitting.current = false;
      setPending(false);
    }
  }

  return <form className="panel upload-panel" onSubmit={(event) => void submit(event)}
    onChange={() => { attempt.current = null; }}>
    <fieldset disabled={pending}>
      <legend>{document ? 'Add a version' : 'Upload a document'}</legend>
      {document
        ? <input type="hidden" name="title" value="Document version" />
        : <label>Document title<input name="title" maxLength={240} required /></label>}
      <label>Version label<input name="version_label" maxLength={80} required /></label>
      <label>Source file<input name="file" type="file" accept=".html,.htm,.md,.markdown,.txt" required
        onChange={(event) => {
          const file = event.target.files?.[0];
          setFileDetails(file ? `${file.name} · ${file.size.toLocaleString()} bytes` : '');
        }} /></label>
      <p className="field-help">{fileDetails || 'UTF-8 HTML, Markdown or text up to 10 MiB.'}</p>
      <label>Source notice<textarea name="source_notice" maxLength={4000} rows={2} required /></label>
      <label className="rights-checkbox">
        <input name="rights_confirmed" type="checkbox" value="true" required /> I have rights to process this file locally.
      </label>
      {problem && <p role="alert">{problem}</p>}
      <button type="submit">{pending ? 'Submitting…' : document ? 'Upload version' : 'Upload document'}</button>
    </fieldset>
  </form>;
}

function SourceReader({ tenant, version }: { tenant: string; version: string }) {
  const source = useQuery({ queryKey: [tenant, 'source', version],
    queryFn: ({ signal }) => readSource(tenant, version, signal) });
  if (source.isPending) return <p role="status">Loading source…</p>;
  if (source.isError) return <p role="alert">{errorMessage(source.error)}</p>;
  return <article className="panel source-reader">
    <h3>Source preview</h3>
    {source.data.filename && <p>{source.data.filename}</p>}
    <p>{source.data.notice}</p>
    <details><summary>Source provenance</summary>
      <dl><dt>SHA-256</dt><dd><code>{source.data.source_sha256}</code></dd>
        <dt>Parser revision</dt><dd>{source.data.parser_revision}</dd></dl>
    </details>
    {source.data.sections.map((section) => <section key={section.id} id={`source-${section.id}`}>
      {section.heading && <h4>{section.heading}</h4>}
      <pre>{section.content}</pre>
    </section>)}
  </article>;
}

type Progress = { phase: string; attempt_count: number };
type ProgressEvent = Progress & { version_id: string; document_id: string };
const terminal = (version: DocumentVersion) => ['ready', 'rejected'].includes(version.status);

export function CollectionDocuments({ tenant, collection, canWrite, onUnauthorized }: {
  tenant: string; collection: string; canWrite: boolean; onUnauthorized: () => void;
}) {
  const [cursor, setCursor] = useState('');
  const [search, setSearch] = useSearchParams();
  const documentId = search.get('document') ?? '';
  const selected = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(documentId) ? documentId : '';
  const [openUpload, setOpenUpload] = useState(false);
  const [preview, setPreview] = useState('');
  const [focusVersion, setFocusVersion] = useState('');
  const focusUploadedVersion = useCallback((row: HTMLLIElement | null) => { row?.focus(); }, []);
  const [progress, setProgress] = useState<Record<string, Progress>>({});
  const [live, setLive] = useState(false);
  const [cancelProblem, setCancelProblem] = useState('');
  const [cancelling, setCancelling] = useState('');
  const cancelKeys = useRef(new Map<string, string>());
  const list = useQuery({ queryKey: [tenant, 'documents', collection, cursor],
    queryFn: ({ signal }) => listDocuments(tenant, collection, cursor, signal) });
  const detail = useQuery({ queryKey: [tenant, 'document', selected], enabled: Boolean(selected),
    queryFn: ({ signal }) => readDocument(tenant, selected, signal) });
  const document = detail.data?.collection_id === collection ? detail.data : undefined;
  const refresh = detail.refetch;
  const refreshList = list.refetch;

  useEffect(() => {
    if (!selected) return;
    let stream: EventSource;
    let retryTimer: number | undefined;
    let refreshTimer: number | undefined;
    let retryDelay = 1500;
    let lastId = 0n;
    setProgress({});

    function connect() {
      stream = new EventSource(eventUrl(tenant));
      stream.onopen = () => { setLive(true); retryDelay = 1500; };
      stream.onerror = () => {
        setLive(false);
        setProgress({});
        void refresh();
        // EventSource retries network errors itself and carries Last-Event-ID.
        // A closed response (for example, a busy service) needs a new stream.
        if (stream.readyState === EventSource.CLOSED) {
          retryTimer = window.setTimeout(connect, retryDelay);
          retryDelay = Math.min(30000, retryDelay * 2);
        }
      };
      stream.addEventListener('resync_required', (event: MessageEvent<string>) => {
        lastId = BigInt(event.lastEventId);
        setProgress({});
        void refresh();
        void refreshList();
      });
      stream.addEventListener('job.progress', (event: MessageEvent<string>) => {
        const id = BigInt(event.lastEventId);
        if (id <= lastId) return;
        lastId = id;
        const update = JSON.parse(event.data) as ProgressEvent;
        if (update.document_id !== selected) return;
        setProgress((previous) => ({ ...previous, [update.version_id]: update }));
        if (refreshTimer === undefined) {
          refreshTimer = window.setTimeout(() => { refreshTimer = undefined; void refresh(); }, 100);
        }
      });
    }
    connect();
    return () => {
      stream.close();
      window.clearTimeout(retryTimer);
      window.clearTimeout(refreshTimer);
      setLive(false);
    };
  }, [tenant, selected, refresh, refreshList]);

  useEffect(() => {
    if (live || !selected) return;
    const interval = window.setInterval(() => { void refresh(); }, 5000);
    return () => window.clearInterval(interval);
  }, [live, selected, refresh]);

  useEffect(() => {
    const error = list.error ?? detail.error;
    if (error instanceof ApiError && [401, 403, 404].includes(error.status)) onUnauthorized();
  }, [list.error, detail.error, onUnauthorized]);

  function select(id: string) {
    setSearch({ document: id }, { replace: true });
    setPreview('');
    setFocusVersion('');
    setProgress({});
    setCancelProblem('');
    setOpenUpload(false);
  }

  function saved(id: string, versionId: string) {
    if (id !== selected) select(id);
    else void refresh();
    setFocusVersion(versionId);
    if (cursor) setCursor('');
    else void refreshList();
    setOpenUpload(false);
  }

  async function cancel(job: string) {
    setCancelProblem('');
    setCancelling(job);
    const key = cancelKeys.current.get(job) ?? crypto.randomUUID();
    cancelKeys.current.set(job, key);
    try {
      await cancelIngestion(tenant, job, key);
      cancelKeys.current.delete(job);
      await refresh();
    } catch (error) {
      setCancelProblem(errorMessage(error));
    } finally {
      setCancelling('');
    }
  }

  const currentVersion = document?.versions[0];
  const phase = (version: DocumentVersion) => {
    if (version.status === 'ready') return 'ready';
    if (version.status === 'rejected') return version.validation.error_code === 'cancelled' ? 'cancelled' : 'failed';
    return progress[version.id]?.phase ?? version.phase ?? version.status;
  };
  if (list.isError) return <section className="panel">
    <p role="alert">{errorMessage(list.error)}</p>
    <button type="button" onClick={() => void refreshList()}>Retry documents</button>
  </section>;
  return <>
    <div className="document-toolbar">
      <h2>{list.data?.collectionName ?? 'Documents'}</h2>
      {canWrite && <button type="button" className="secondary" aria-expanded={openUpload}
        onClick={() => setOpenUpload(!openUpload)}>{openUpload ? 'Close upload' : 'New document'}</button>}
    </div>
    {openUpload && <UploadPanel tenant={tenant} collection={collection} onSaved={saved} reload={() => void refresh()} />}
    <div className="document-layout">
      <section className="panel document-list" aria-label="Documents in this collection">
        {list.isPending ? <p role="status">Loading documents…</p>
          : list.data?.items.length ? <ul>{list.data.items.map((item) => <li key={item.id}>
            <button type="button" className="secondary" aria-pressed={selected === item.id}
              onClick={() => select(item.id)}>{item.title}</button></li>)}</ul>
          : <p>No documents in this collection.</p>}
        {(cursor || list.data?.nextCursor) && <div className="pagination">
          {cursor && <button type="button" className="secondary" onClick={() => setCursor('')}>First page</button>}
          {list.data?.nextCursor && <button type="button" className="secondary"
            onClick={() => setCursor(list.data?.nextCursor ?? '')}>Next page</button>}
        </div>}
      </section>
      <div className="document-detail">
        {selected && (detail.isPending ? <p role="status">Loading versions…</p>
          : detail.isError || !document ? <section className="panel">
            <p role="alert">This document is unavailable.</p>
            <button type="button" onClick={() => void refresh()}>Retry document</button>
          </section> : <>
            <section className="panel">
              <h3>{document.title}</h3>
              {document.versions.some((version) => !terminal(version)) && !live &&
                <p role="status">Live updates unavailable. Checking progress periodically.</p>}
              {cancelProblem && <p role="alert">{cancelProblem}</p>}
              {document.versions.length ? <ol className="versions" aria-label="Document versions">
                {document.versions.map((version) => <li key={version.id} tabIndex={-1}
                  ref={version.id === focusVersion ? focusUploadedVersion : undefined}>
                  <div><strong>{version.label}</strong>
                    <span role="status">{phases[phase(version)] ?? phase(version)}</span>
                    {version.validation.error_code &&
                      <p>{errors[version.validation.error_code] ?? 'Processing failed. Review the file and try again.'}</p>}
                  </div>
                  {version.status === 'ready' && <button type="button" className="secondary"
                    onClick={() => setPreview(preview === version.id ? '' : version.id)}>
                    {preview === version.id ? 'Close source' : 'Read source'}</button>}
                  {canWrite && version.job_id && !terminal(version) && <button type="button" className="secondary"
                    disabled={Boolean(cancelling)} onClick={() => void cancel(version.job_id!)}>
                    {cancelling === version.job_id ? 'Cancelling…' : 'Cancel ingestion'}</button>}
                </li>)}
              </ol> : <p>No versions are available.</p>}
            </section>
            {preview && document.versions.some((version) => version.id === preview && version.status === 'ready') &&
              <SourceReader tenant={tenant} version={preview} />}
            {canWrite && currentVersion && document.source_kind === 'upload' && <UploadPanel key={selected} tenant={tenant}
              collection={collection} document={selected} version={currentVersion}
              onSaved={saved} reload={() => void refresh()} />}
          </>)}
      </div>
    </div>
  </>;
}
