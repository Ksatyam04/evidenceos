# EvidenceOS architecture

The E00 doctor is a standalone Python command with no application dependencies. It reads native Windows inventory, checks the configured loopback ports and queries read-only PostgreSQL catalog metadata with the existing migration and runtime identities. The [Windows setup notes](windows-setup.md) record the verified environment.

## E01 runtime

- `scripts/project.py` is the command entry point. `scripts/foundation.py` runs and verifies the foundation and uses the project `.venv` when called from the system interpreter and that environment exists.
- The fixture worker stages the original synthetic inputs with their SHA-256 digest. It checks the queued job against the checked-in source and records expected and observed values in an atomic JSON report. Its checks cover UTF-8, NUL rejection, byte limits and membership rules for synthetic identities. Its input is the checked-in fixture, through the project CLI.
- FastAPI provides `GET /health/live`, `GET /health/ready` and `GET /openapi.json`. The health routes return `{"status":"ok"}` on success, following the shared API contract. Readiness uses the configured non-owner role and native `psql` to perform a read-only catalog probe on the existing PostgreSQL 17 database. A failed prerequisite produces HTTP 503 with `application/problem+json`. Health responses expose operational status only and use `Cache-Control: no-store`. Tenant routes belong to the authenticated workspace milestones.
- The local connection panel displays pending, ready, database-unavailable and API-unavailable states and can retry. Vite environment-file loading is disabled.
- Smoke and browser verification use ephemeral loopback endpoints. Each verification run builds into its own directory. The browser check exercises that build with actual readiness and simulates a disconnect before confirming recovery against the live API. The verification manifest identifies the base commit and working tree, records the Python runtime and check outcomes, and lists available artifacts in ignored `.cache/verification`.

## E02 migrations and tenant authorization

`scripts.database` uses the configured native `psql` to apply the versioned authorization migration after the shared and domain baselines. The migration records its checksum transactionally and gives the runtime role explicit grants. PostgreSQL combines the baseline tenant policy with a restrictive policy that checks the session's user and active membership. Collection and upload-document metadata writes apply further role checks, and composite foreign keys enforce tenant ownership of referenced records. The [database authorization runbook](database-authorization.md) describes the transaction interface, grant boundaries and real PostgreSQL checks.

## E03 authenticated workspace

React Router links each workspace and section directly. The shell uses a persistent navigation rail on desktop and a wrapping navigation row on mobile. The main pane uses a restrained serif heading and shows real records, empty states, pending requests and retryable failures. Route changes focus the heading and mark the current link. The Settings route shows the current membership role.

Vite proxies health and `/api/v1/` on the frontend origin. The browser sends a product-scoped HttpOnly, SameSite=Lax session cookie on same-origin requests. Sign-in obtains a one-use CSRF token bound to a separate pre-auth cookie. Sign-out obtains an authenticated CSRF token bound to the session. Mutations validate the exact loopback frontend origin. Sessions rotate on login and revoke on sign-out. Local passwords use the pinned Argon2id profile and a maximum of two concurrent verifications. The API reads only the account’s salt for the calculation, then a database function consumes the challenge and compares the proof before issuing a session. Authentication tables remain private to the database owner.

Each tenant list request binds the session and tenant in a short PostgreSQL transaction on the runtime role. The API omits deleted collections and archived investigations. Evaluation responses include suite metadata only. Paging cursors are bound to the session, tenant and list. React keeps tenant queries in a separate in-memory client and discards it on tenant or role changes and sign-out. List reads that fail authorization hide results and paging controls and trigger a session check. Queries let the browser report network failures while offline, so the route can offer a retry. The connection indicator rechecks readiness on browser connectivity changes. HTTP responses use `Cache-Control: no-store`.

The browser gate serves the built React app through Vite and uses the actual API and PostgreSQL runtime role with generated synthetic credentials and rows in a disposable schema. It delays real session and list requests to verify loading states, and uses browser offline mode to verify failure and recovery. Component fixtures use isolated in-memory routing and mocked HTTP. Screenshots and the browser report stay in the ignored verification cache.

## E04 upload parser

`backend.app.upload_parser.parse_upload` accepts already-quarantined bytes, a display basename, a processing-rights declaration and a source notice. It supports `.html`, `.htm`, `.md`, `.markdown` and `.txt`. Name validation rejects path syntax, including Windows drives, device names and alternate streams. The worker checks known binary signatures and text control characters, decodes strict UTF-8 with an optional BOM and normalizes line endings. The filename is display metadata.

HTML extraction emits plain text with heading and code content. Sections keep eligible source IDs and legacy named anchors, up to 128 printable characters without whitespace, and receive generated anchors when needed. Script, style, embedded document, template and foreign-markup contents are discarded, along with resource attributes. Entity handling uses Python's built-in HTML references. External declarations are ignored. Markdown recognizes ATX and simple Setext headings and preserves fenced code, links and inline markup as literal text. Source views must render extracted values as text and percent-encode structured anchors when building fragment links. Parsing uses only local Python code and does not load external resources.

The default ceilings are 10 MiB on input, 2 million characters during extraction, 20,000 sections and chunks, and 60 seconds for the child process exchange. Callers can tighten these ceilings. HTML also caps pending markup and delivered comment bodies at 65,536 characters, and suppressed markup at 64 nesting levels. Chunks are section-local spans of up to 1,000 characters, with a heading used when the section body is empty. Limit failures return a stable rejection code and no partial parse. Successful results include the SHA-256 of the original bytes, source notice, parser and chunker revisions and a false truncation flag. Durable ingestion will persist provenance alongside authorized versions and record tokenizer revisions when it tokenizes the chunks.

The checked-in examples under `backend/tests/fixtures/documents` are original synthetic test inputs. The parser suite also generates boundary-sized inputs and exercises a real subprocess deadline, including a child that stops reading stdin on Windows. The suite runs independently of the database, model and remote sources. Gold review and final evaluation follow the separate [evaluation contract](../ML_EVALUATION.md).

## E05 durable ingestion

The owner or editor uploads into an existing collection over the same-origin API. The API checks the session, tenant, role and CSRF before reading a bounded multipart body. It requires the source notice and processing-rights declaration. PostgreSQL rechecks the mutation authorization, collection upload policy and target document before one commit creates the opaque stored-file record, quarantined bytes, version, job, audit entry, queued event and receipt. The content travels to native `psql` as protocol parameters. Raw bytes live in a private, tenant-scoped PostgreSQL table keyed by the shared file ID.

A version append locks the document and checks the latest visible version as its parent, including rejected or cancelled versions. Version labels are unique per document and sequence numbers increase even when an older version is hidden. The previous version's bytes, hash and extracted text remain immutable. Upload and cancellation receipts are scoped to tenant, actor, operation and request key. An identical replay returns the original receipt for 30 days. An expired key returns a conflict and its record continues to prevent accidental resubmission with the same key.

The worker claims jobs with `FOR UPDATE SKIP LOCKED`, a 120-second fenced lease and a durable attempt row. It uses the non-owner runtime login and a local key to invoke the two ingestion worker functions. Those functions enter one tenant's forced row-security context for each claim or transition. The key authorizes this local worker to process ingestion for all configured tenants. The HTTP API has the runtime login, which has no direct raw-byte read or job update grants. Each claim and phase checks the originating uploader's active editing access, live source scope and collection upload policy. A replacement claims the same job after lease expiry and an exponential retry delay with jitter, then marks the prior attempt expired. Three exhausted attempts settle as a dead letter. An unexpected process failure leaves its lease recoverable on worker restart.

Parsing runs in the bounded subprocess. The worker records parsing, chunking and publishing as durable events. The final transaction saves all sections and chunks, makes the file available, marks the version ready and commits the terminal event. Source SHA-256 and parser/chunker revisions are recorded, with `whitespace-v1` for the chunk token estimate. The reader displays plain text, including the source notice and provenance. A rejection or cancellation invalidates the lease, removes quarantine bytes and leaves prior published versions accessible. Cancelling a completed job preserves its publication. A ready source has readable sections and durable chunks eligible for an explicit index build.

The document pane subscribes to cookie-authenticated SSE and polls the authorized document snapshot every five seconds when the stream is unavailable. Each server poll rechecks access, roughly once per second while idle. Writes serialize event ID allocation per tenant so replay cannot skip a late commit. The stream replays up to seven days or the latest 500 visible ingestion events, whichever is smaller, with a ten-second idle heartbeat. An initial connection, empty snapshot reconnect or a cursor outside the visible retention window emits `resync_required` and the collection and document panes reload from PostgreSQL. The document snapshot includes the current durable phase of each ingestion. The source reader also supports authorized ready versions created before ingestion-job tracking, with the filename omitted where unavailable. Historical event and receipt cleanup is future maintenance.

## E06 hybrid retrieval

An authorized editor or owner queues a build for explicit ready versions in one collection. The worker shares the existing local key and PostgreSQL job infrastructure. Index jobs use a 15-minute fenced lease. A claimed job rechecks the requester, collection and ready sources before reading chunks and again before committing. The build is limited to 2,000 chunks. PostgreSQL checks the pinned ranking configuration, source coverage, positive integer term counts and finite unit-length vectors before marking the revision ready. A single transaction records the private artifacts, source and model provenance and digests. Members can poll the authorized job record.

An owner promotes a ready revision in a collection-locked transaction. Promotion checks the live source manifest, model metadata, full artifact digest and row coverage. Each chunk digest binds the passage text to its section ID, anchor, section and chunk positions, and chunk tokenizer revision. The prior active revision, new active revision, audit event and idempotency receipt change in the same commit. The partial unique index permits one active revision per collection. A superseded revision is still usable by explicit pin while its requested sources remain readable.

Search reads the requested source versions in one authorized PostgreSQL snapshot, checks their artifact digests and ranks only their eligible chunks. BM25 derives corpus statistics from those chunks. Dense and RRF encode the question on CPU. A fresh read rechecks membership, the pinned revision, source scope and artifact integrity before returning results. The runtime role has no direct reads on the derived artifact table. There is no retrieval result cache. See the [retrieval runbook](retrieval.md) for the model pins, API workflow and checks.

## E08 hardware trial

`scripts/model_trial.py` runs a standalone Windows CPU probe within the project cache. It checks the official model and runtime archive digests before starting a single authenticated llama.cpp process at `127.0.0.1:8080`. The script exercises the GGUF chat template using fixed synthetic evidence and records token counts, timing, output checks and Windows process memory counters. It stops its child process after completion or a timeout or resource failure. It operates independently of FastAPI, the worker and PostgreSQL. The [trial runbook](model-trial.md) records the exact pins, limits and observed results.

## E14 stored passage inspection

The collection URL holds the document and version IDs and an optional stored section ID. React opens a version only when the authorized document detail lists it as ready in the selected collection. `getVersionSource` checks the session and live source scope against PostgreSQL and supplies the ordered sections and version provenance. The client keeps this response in the tenant's in-memory query client under its document and version IDs. It checks the returned document ID and resolves the selected section only within that response. Original source anchors are shown as text because the durable link uses the stored section UUID. Source content renders literally, with whitespace preserved.

The reader renders one passage and up to six outline links at a time. Previous and next follow stored order, and the outline filters all headings and anchors in the authorized version. On narrow screens the evidence pane sits below the reading pane. Selecting a passage focuses its heading. The unavailable state offers explicit recovery within the same source version, and source failures replace the displayed passage. These links are available for source inspection ahead of retrieval and generated citations.

## Product design

```mermaid
flowchart LR
    node0["Upload"]
    node1["Index"]
    node2["Retrieve"]
    node3["Generate evidence"]
    node4["Confirm draft"]
    node0 --> node1 --> node2 --> node3 --> node4
```

The PostgreSQL worker processes ingestion and index builds. The database places common identity, files, jobs and events in [shared core](../shared/core.sql), with [domain tables](../schema.sql) for immutable sources, index/model versions, tools and evaluation. The planned local CPU generator proposes drafts through bounded tools, with a separate authorized editor confirmation of the exact payload.

The [UI contract](../UI_SPEC.md), [domain API](../API.yaml), [shared API](../shared/COMMON_API.yaml) and [evaluation contract](../ML_EVALUATION.md) describe the remaining implementation. The evaluation plan separates fixtures from measured model runs and requires human-reviewed questions and a one-time final holdout.

## E07 saved research

An investigation belongs to one collection. The browser selects a document and explicit ready versions. It can queue a hybrid index build and poll the shared job endpoint. After the job succeeds, it looks up the exact revision within the collection before offering it for use, including revisions that fall outside the first page of the index list. The retrieval API supports up to 40 selected versions and the workspace saves the top five ranked excerpts. The browser shows up to 25 recent searches and comparisons per investigation, and saved result URLs remain directly addressable.

The API validates the session and mutation CSRF, then calls PostgreSQL entry points that recheck active editor or owner membership. Retrieval ranks through the existing E06 code. A short final PostgreSQL transaction rechecks and pins the exact index manifest, scope and hit membership, then saves the run, hits, completed shared job and idempotency receipt together. The configuration includes source and index identities, embedding weight and tokenizer hashes, runtime and retrieval parameters. Prompt and generator revisions are absent in retrieval mode.

Version reviews compare two ready versions of one document. They align stable source anchors first, then unique trimmed headings, and save a report with exact section IDs, version hashes and bounded excerpts. The report includes the total change count and displays up to 200 changed, added or removed sections. Reviews provide source differences. Generated implications and draft proposals belong to the later generation workflow.

Reads bind the current session and tenant, reject inaccessible collections and check the saved version scope again. Saved search reads also validate the pinned index and manifest before assembling citations from stored chunks. Deleted versions hide affected results, tasks and history text. Feedback rows record the actor and stay separate from evaluation data. Only the submitting account sees its latest rating through the browser API. Audit records contain operation and resource IDs. Query and comparison requests finish within one browser request and return an HTTP 200 receipt with a completed job ID.
