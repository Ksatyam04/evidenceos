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

`backend.app.upload_parser.parse_upload` accepts already-quarantined bytes, a display basename, a processing-rights declaration and a source notice. It supports `.html`, `.htm`, `.md`, `.markdown` and `.txt`. Name validation rejects path syntax, including Windows drives, device names and alternate streams. The worker checks known binary signatures and text control characters, decodes strict UTF-8 with an optional BOM and normalizes line endings. The filename is never used to open a file. Authenticated upload routes, streaming intake and tenant-scoped quarantine storage belong to E05.

HTML extraction emits plain text with heading and code content. Sections keep eligible source IDs and legacy named anchors, up to 128 printable characters without whitespace, and receive generated anchors when needed. Script, style, embedded document, template and foreign-markup contents are discarded, along with resource attributes. Entity handling uses Python's built-in HTML references. External declarations are ignored. Markdown recognizes ATX and simple Setext headings and preserves fenced code, links and inline markup as literal text. Source views must render extracted values as text and percent-encode structured anchors when building fragment links. Parsing uses only local Python code and does not load external resources.

The default ceilings are 10 MiB on input, 2 million characters during extraction, 20,000 sections and chunks, and 60 seconds for the child process exchange. Callers can tighten these ceilings. HTML also caps pending markup and delivered comment bodies at 65,536 characters, and suppressed markup at 64 nesting levels. Chunks are section-local spans of up to 1,000 characters, with a heading used when the section body is empty. Limit failures return a stable rejection code and no partial parse. Successful results include the SHA-256 of the original bytes, source notice, parser and chunker revisions and a false truncation flag. Durable ingestion will persist provenance alongside authorized versions and record tokenizer revisions when it tokenizes the chunks.

The checked-in examples under `backend/tests/fixtures/documents` are original synthetic test inputs. The parser suite also generates boundary-sized inputs and exercises a real subprocess deadline, including a child that stops reading stdin on Windows. The suite runs independently of the database, model and remote sources. Gold review and final evaluation follow the separate [evaluation contract](../ML_EVALUATION.md).

## E08 hardware trial

`scripts/model_trial.py` runs a standalone Windows CPU probe within the project cache. It checks the official model and runtime archive digests before starting a single authenticated llama.cpp process at `127.0.0.1:8080`. The script exercises the GGUF chat template using fixed synthetic evidence and records token counts, timing, output checks and Windows process memory counters. It stops its child process after completion or a timeout or resource failure. It operates independently of FastAPI, the worker and PostgreSQL. The [trial runbook](model-trial.md) records the exact pins, limits and observed results.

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

The next tenant-workspace milestones add a PostgreSQL-backed worker for durable ingestion and query jobs. The database design places common identity, files, jobs and events in [shared core](../shared/core.sql), followed by [domain tables](../schema.sql) for immutable sources, index/model versions, tools and evaluation. Both active membership and tenant/version scope must be enforced. The planned local CPU model proposes drafts through bounded tools, with a separate authorized editor confirmation of the exact payload.

The [UI contract](../UI_SPEC.md), [domain API](../API.yaml), [shared API](../shared/COMMON_API.yaml) and [evaluation contract](../ML_EVALUATION.md) describe the remaining implementation. The evaluation plan separates fixtures from measured model runs and requires human-reviewed questions and a one-time final holdout.
