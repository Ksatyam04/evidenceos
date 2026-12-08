# EvidenceOS interface contract

## Navigation and persistent state

Use a responsive React/TypeScript application with tenant selector and navigation for Collections, Investigations, Change Reviews, Evaluation Registry and Settings. The header shows connection status and current tenant; switching tenants clears in-memory query, evidence and model context caches. Maintain keyboard focus, labeled controls and text equivalents for progress indicators. Never convey success or warning by color alone.

| Screen | Required behavior |
| --- | --- |
| Collections | Create/name collections; list version count, last index state and active revision; owner manages policies/deletion. |
| Collection detail | Upload new documents, add versions, inspect notices/privacy, preview sanitized text, search within selected versions and see ingestion errors. |
| Investigation | Saved title/history, scope chips, question composer, live retrieval/generation phases, cited answer, evidence drawer and feedback. |
| Change review | Select explicit old/new versions, inspect aligned section changes, generated implications and supporting passages; prepare a draft note. |
| Draft confirmation | Display complete immutable proposal, citations, scope, expiration and exact-content identity; require explicit editor confirmation. |
| Evaluation registry | Import drafts, show split counts and review status, inspect source passages and approve or reject exact item revisions. Owners freeze the dataset manifest. Configuration hashes, model provenance and results belong to evaluation execution. |
| Settings | Owner-controlled source policy/model activation, membership and measured local hardware report; no subscription sales flow. |

## Upload and job states

Accept only the formats and limits in `SPEC.md`. Show filename, byte size, source/version label, rights notice and local-processing statement before submission. Reject obvious invalid files immediately, then display authoritative server validation. Never pretend a rejected document was indexed.

Render queued → parsing → chunking → indexing → ready, or actionable failed/cancelled status. SSE events identify the authorized tenant/job and carry sequence cursors; reconnect with Last-Event-ID, deduplicate events and refetch state after a resync event. Poll the shared job endpoint when streaming fails. Progress is phase-based and can be indeterminate; never invent a percentage. Duplicate submission reuses the idempotency key until the outcome is resolved.

## Answers and reviews

### Stored source reader

Open a ready version from Collections. Place the document and version above a paper-white reading pane and a pale green evidence pane. Use the existing Georgia heading and Segoe UI text, 16 px passage text, 16–24 px spacing and the workspace teal `#165c58` for links and focus. Let the passage use the wider column on desktop. Stack the reading and evidence panes on narrow screens and provide a shortcut to the passage finder.

Use the stored order for previous and next navigation. The evidence pane offers a bounded outline filtered by heading or source anchor. A passage link pins the workspace, collection, document, version and stored section ID. Opening it focuses the passage heading. An unknown section has an explicit unavailable state with a link to the first passage of the same version. Keep source text literal and show the original notice, anchor, SHA-256 and parser revision. The reader handles stored passages independently of generated answers.

### Generated answers and change reviews

Show retrieval-only or generated mode prominently. When no usable generator exists, explain partial LLM coverage and preserve evidence search. An explicit generation request must fail visibly instead of silently changing mode. Display source/version, quoted passage, section link and snapshot identity for each citation. A citation link alone is not a support score.

Keep comparison reports distinct from proposed actions. A draft note contains observed change, affected behavior, suggested verification steps, limitations and citations; it does not execute a migration. The confirmation button stays disabled for viewers, expired proposals, changed content or revoked scope. Confirmation sends the server-issued token and exact hash with CSRF/idempotency protection. Editing content requires a new proposal and token. Repeated clicks return the original note.

Provide empty, loading, offline, quota/resource, validation, forbidden, deleted-source and stale-index states. Feedback is a private correction signal, never automatic gold truth. Do not expose another tenant’s names through errors, autocomplete, counters, saved URLs or browser caches. Real screenshots and end-to-end tests must show a fresh upload progressing into a cited answer and confirmed draft.
