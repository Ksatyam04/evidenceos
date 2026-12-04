import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useLocation } from 'react-router';
import { ApiError, readSource, type DocumentVersion, type Source } from './api';

const outlineSize = 6;

function passageLabel(section: Source['sections'][number], index: number) {
  return section.heading || `Passage ${index + 1}`;
}

function SourceProvenance({ source }: { source: Source }) {
  return <>
    <p className="source-notice">{source.notice}</p>
    <details className="passage-provenance">
      <summary>Source provenance</summary>
      <dl>
        <dt>SHA-256</dt><dd><code>{source.source_sha256}</code></dd>
        <dt>Parser revision</dt><dd>{source.parser_revision}</dd>
      </dl>
    </details>
  </>;
}

function SourcePassages({ source, version, passage }: { source: Source; version: string; passage: string | null }) {
  const [filter, setFilter] = useState('');
  const passageHeading = useRef<HTMLHeadingElement>(null);
  const outlineFilter = useRef<HTMLInputElement>(null);
  const { key } = useLocation();
  const { sections } = source;
  const index = passage === null ? 0 : sections.findIndex((section) => section.id === passage);
  const current = sections[index];

  useEffect(() => { passageHeading.current?.focus(); }, [key]);

  function passageLink(id: string) {
    return `?${new URLSearchParams({ document: source.document_id, version, passage: id })}`;
  }

  if (!current) return <div className="source-state">
    <h4 ref={passageHeading} tabIndex={-1}>{passage === null ? 'No passages in this version' : 'Passage unavailable'}</h4>
    <p>{passage === null ? 'This version has no stored sections.' : 'The linked passage isn’t available in this version.'}</p>
    {sections[0] && <Link to={passageLink(sections[0].id)}>Open first passage</Link>}
    <SourceProvenance source={source} />
  </div>;

  const term = filter.trim().toLowerCase();
  const start = Math.max(0, Math.min(index - 2, sections.length - outlineSize));
  const outline = term
    ? sections.flatMap((section, position) =>
      [passageLabel(section, position), section.anchor].some((value) => value.toLowerCase().includes(term))
        ? [position] : [])
    : sections.slice(start, start + outlineSize).map((_, offset) => start + offset);

  return <div className="source-panes">
    <article className="passage-reading" aria-labelledby="passage-heading">
      <nav className="passage-navigation" aria-label="Passage navigation">
        <span>Passage {index + 1} of {sections.length}</span>
        <div>
          {sections[index - 1] && <Link to={passageLink(sections[index - 1].id)} rel="prev">Previous passage</Link>}
          {sections[index + 1] && <Link to={passageLink(sections[index + 1].id)} rel="next">Next passage</Link>}
        </div>
      </nav>
      <h4 id="passage-heading" ref={passageHeading} tabIndex={-1}>{passageLabel(current, index)}</h4>
      {current.content ? <p className="passage-text">{current.content}</p>
        : <p className="passage-empty">This passage contains no body text.</p>}
      <button type="button" className="secondary passage-browse" onClick={() => outlineFilter.current?.focus()}>
        Browse passages
      </button>
    </article>
    <aside className="passage-evidence" aria-labelledby="passage-evidence-heading">
      <h4 id="passage-evidence-heading">Passage evidence</h4>
      <dl className="passage-anchor">
        <dt>Source anchor</dt><dd>{current.anchor ? <code>{current.anchor}</code> : 'No anchor stored'}</dd>
      </dl>
      <Link className="passage-permalink" to={passageLink(current.id)}>Permalink to this passage</Link>
      <nav className="passage-outline" aria-label="Passage outline">
        <label htmlFor="passage-filter">Find a passage</label>
        <input id="passage-filter" ref={outlineFilter} type="search" maxLength={240}
          placeholder="Heading or source anchor" value={filter} onChange={(event) => setFilter(event.target.value)} />
        <p className="passage-results" role="status">
          {term && (outline.length === 0 ? 'No matching passages.' :
            `Showing ${Math.min(outline.length, outlineSize)} of ${outline.length} matching passages.`)}
        </p>
        <ol>
          {outline.slice(0, outlineSize).map((position) => {
            const section = sections[position];
            return <li key={section.id}><Link to={passageLink(section.id)}
              aria-current={position === index ? 'location' : undefined}>
              <span className="outline-number">{position + 1}</span><span>{passageLabel(section, position)}</span>
            </Link></li>;
          })}
        </ol>
      </nav>
      <SourceProvenance source={source} />
    </aside>
  </div>;
}

export function SourceReader({ tenant, documentId, title, version, passage, onClose, onUnauthorized }: {
  tenant: string; documentId: string; title: string; version: DocumentVersion; passage: string | null;
  onClose: () => void; onUnauthorized: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const source = useQuery({ queryKey: [tenant, 'source', documentId, version.id],
    queryFn: async ({ signal }) => {
      const result = await readSource(tenant, version.id, signal);
      if (result.document_id !== documentId) throw new ApiError(404, 'not_found');
      return result;
    } });
  const status = source.error instanceof ApiError ? source.error.status : undefined;
  const unavailable = status === 401 || status === 403 || status === 404;
  useEffect(() => { if (source.isPending) heading.current?.focus(); }, [source.isPending]);
  useEffect(() => { if (unavailable) onUnauthorized(); }, [unavailable, onUnauthorized]);

  return <section className="panel source-reader" aria-label="Source reader">
    <header className="source-header">
      <div>
        <h3 ref={heading} tabIndex={-1}>{title} · {version.label}</h3>
        {!source.isError && source.data?.filename && <p>{source.data.filename}</p>}
      </div>
      <button type="button" className="secondary" onClick={onClose}>Back to versions</button>
    </header>
    {source.isPending ? <p className="source-state" role="status">Loading source…</p>
      : source.isError ? <div className="source-state">
        <p role="alert">{unavailable ? 'This source version is unavailable.' : 'The source could not be loaded. Check your connection and retry.'}</p>
        {!unavailable && <button type="button" className="secondary" onClick={() => void source.refetch()}>Retry source</button>}
      </div>
      : <SourcePassages source={source.data} version={version.id} passage={passage} />}
  </section>;
}
