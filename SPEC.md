# EvidenceOS: dynamic evidence workspace

## Product and completion boundary

EvidenceOS is an authenticated workspace where a team imports technical documents, maintains versions, investigates behavior changes, checks cited answers and confirms useful draft change notes. PostgreSQL 16/17 documentation is a licensed demonstration corpus, not the only supported content. Acceptance requires a newly uploaded document and a second version to become searchable through the interface without rebuilding application code.

The complete AI-product milestone includes actual local generation and its separate evaluation. A working ingestion/retrieval product remains useful when hardware cannot support generation, but its status is **partial LLM coverage**, never full AI completion. These documents are implementation contracts; no application, performance result or hardware capability is asserted to exist.

## Users and journeys

Owners manage membership, source policies, model activation and collection deletion. Editors upload/version documents, start investigations, compare versions, submit feedback and explicitly confirm draft notes. Viewers read existing authorized content. Every operation derives the user from the session and verifies active tenant membership; a tenant ID in a URL is not authorization.

1. Create a collection, upload HTML/Markdown/text, inspect validation findings and follow queued, parsing, chunking and indexing progress.
2. Ask a version-scoped question in a saved investigation; observe retrieval/generation progress, read cited sections and flag an unsupported answer.
3. Upload a changed version, compare old/new sections, review migration implications and propose a draft note containing evidence and a verification checklist.
4. Review the exact proposed note, then confirm it explicitly. The server reauthorizes the editor and commits that exact payload once. A model cannot approve its own write.

## Architecture and local deployment

React/TypeScript runs on port 5104; FastAPI on 8104; PostgreSQL 17 uses isolated database `evidenceos_dev`, public schema, port 5432. A PostgreSQL-backed worker processes ingestion, indexing, queries and evaluation. The optional local llama.cpp adapter reaches only `127.0.0.1:8080`. No Redis, paid model endpoint, rented GPU or hosted database is required. Secrets belong in ignored `.env.local`. Native Windows acceptance is required; WSL/Docker are later alternatives. Use shared Python 3.12/Node 24 conventions and product cookie `evidenceos_session`.

Apply root `shared/core.sql` before `schema.sql`. Core owns tenants, users, memberships, stored files, leased jobs, attempts, events, audit and notifications. Domain tables add collections, immutable versions, sections/chunks, model/index revisions, investigations, query/answer records, comparisons, tool traces, confirmations, feedback and evaluations. Composite tenant foreign keys prevent cross-tenant relationships. Apply shared row-security/session-context rules to domain tables; API membership checks remain necessary. Test with the actual non-owner application database role, not a privileged migration account.

Raw uploads stay quarantined until validated. Immutable bytes live under opaque tenant-scoped storage keys; clients never supply filesystem paths. Successful indexing atomically promotes a complete index revision; failure leaves the previous revision usable. Each query pins its source/index/model/prompt versions. Revoked membership, deleted source versions and stale authorization must invalidate access even to saved answers and caches. Deletion jobs remove active raw/derived artifacts and redact affected saved evidence and private evaluation content; document separately retained backup/export limitations.

## Ingestion and retrieval contract

Initial limits are 10 MiB per upload, UTF-8 HTML/Markdown/plain text, 2 million extracted characters, 20,000 chunks per ingestion and a 60-second parser budget. These are configurable product limits to validate on the actual machine. Reject archives, PDFs, executables, binary masquerading as text, invalid encoding and unsafe paths. Disable scripts, external entities, embedded resource loading and raw HTML execution. Sanitize previews; preserve source headings, code and real anchors. Record content hash, parser/chunker revisions, truncation and source/license notices.

Uploaded content requires a processing-rights declaration; private text never leaves the local product. Remote import initially allows only explicit PostgreSQL 16/17 HTTPS pages, with redirect/DNS/address checks and the same limits. The model’s fetch tool reads already stored sections; it does not fetch arbitrary URLs.

Compare BM25, pinned MiniLM dense cosine retrieval and reciprocal-rank fusion. Filter tenant, collection and version scope before candidate retrieval. Separate private indexes, cache keys and inference contexts; never pool customer text into a global index or benchmark. Public model weights may be reused read-only, but document-derived artifacts cannot be shared across tenants.

## Generation, tools and evidence

Trial official Qwen3-1.7B GGUF Q8_0 through a pinned llama.cpp build on existing CPU hardware. Record model/file hash, quantization, tokenizer/chat template, runtime, context budget, RAM and latency; choose actual runtime flags from the tested build. Validate structured claims and citations in trusted code. Unsupported questions should produce qualified abstention.

An optional model-driven workflow has four choices: search sections, fetch a stored section, compare explicit versions and propose a draft change note. Permit at most three total calls, bounded output and one bounded malformed-output repair. The proposal tool only creates a pending proposal. A separate editor confirmation binds tenant, user, canonical content hash, expiry and token; it commits a draft note and audit entry atomically with the idempotency record. No tool sends messages, executes SQL/shell, changes permissions or publishes a note.

The confirmation token is deterministic and server-signed, not a random value that must be recovered from its hash. Use a versioned canonical HMAC-SHA256 message containing a purpose tag, signing-key version, tenant, requesting actor, proposal ID, exact content hash and fixed expiry as integer UTC seconds. Store the key version, token hash and second-precision expiry; keep signing keys in ignored server configuration. The authenticated proposal GET may rederive the identical token only for the still-authorized requesting editor. It never extends the original ten-minute lifetime and never passes the token to the model or logs. Rotation retains the referenced key until pending proposals expire, or explicitly invalidates affected proposals with an audit event. Confirmation rechecks the signature/hash, fixed expiry, active membership, citation authorization and exact payload inside the one-note transaction; an authorized completed idempotent replay returns its original result.

## Sources and notices

Retain [PostgreSQL documentation notices](https://www.postgresql.org/about/licence/) with [16](https://www.postgresql.org/docs/16/) and [17](https://www.postgresql.org/docs/17/) snapshots. Record [MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2), [Qwen GGUF](https://huggingface.co/Qwen/Qwen3-1.7B-GGUF) and [llama.cpp](https://github.com/ggml-org/llama.cpp) revisions/licenses actually used. Uploaded material retains its own rights; application licensing does not relicense it. Unknown hardware suitability, generation quality and throughput remain unknown until measured.
