# EvidenceOS

EvidenceOS is a local document research workspace under development. Owners and editors can upload documents to an existing collection, add immutable versions and follow ingestion progress. Active workspace members can read validated source sections and inspect provenance. The API also supports version-scoped BM25, MiniLM cosine and reciprocal-rank fusion over private collection indexes.

## Run locally on Windows

Use Python 3.12, Node 24 and the existing native PostgreSQL 17 service at `127.0.0.1:5433`. Keep the existing `DATABASE_URL` and `MIGRATION_DATABASE_URL` in `.env.local`. Install the pinned project dependencies and apply pending migrations. See the [Windows setup notes](docs/windows-setup.md).

From the project directory, apply the migrations. If you need a new local account and workspace, run the interactive provisioning command. It asks for a new password with hidden input and creates the account and its workspace together.

~~~powershell
python -m scripts.project migrate
python -m scripts.project provision-local
~~~

Run the API, ingestion and indexing worker, and frontend in separate terminals.

~~~powershell
python -m scripts.project serve
~~~

~~~powershell
python -m scripts.project worker
~~~

~~~powershell
npm.cmd run dev
~~~

Open `http://127.0.0.1:5104` and sign in. Open an existing collection, choose **New document**, and submit a UTF-8 HTML, Markdown or text file up to 10 MiB with a source notice and processing-rights declaration. Choose **Read source** after ingestion succeeds, or **Add a version** to upload a revision to the same document. A newly provisioned workspace needs a collection before it can accept uploads. The connection page checks API and database readiness. FastAPI listens at `http://127.0.0.1:8104`.

The document pane shows durable ingestion phases and offers **Cancel ingestion** while a job is active. Reloading restores the current phase from PostgreSQL. SSE replays retained events and refreshes the document and collection when a cursor has expired. While SSE is unavailable, the selected document refreshes every five seconds. An expired worker lease can be reclaimed after a short retry delay. Sections published before a failed or cancelled upload remain readable by active workspace members.

In a ready source, use **Previous passage**, **Next passage** or **Browse passages** to navigate the stored sections. The evidence pane lets you find headings and source anchors and inspect the source notice and provenance. **Permalink to this passage** opens the same section of the same immutable version after reload. A missing passage shows an unavailable state and offers the first passage of that version when it exists. Opening a passage moves keyboard focus to its heading. **Back to versions** returns focus to the version control.

## Migrate and verify

The migration runner applies versioned authorization, session, ingestion and retrieval changes to the existing baseline. It provisions a local worker key in the ignored `.cache/ingestion-worker.key`. Keep the key private and retain it across restarts. The worker uses the existing runtime login and the key to claim and transition jobs. Smoke uses disposable schemas and independently generated worker keys on the same PostgreSQL service. See the [database authorization runbook](docs/database-authorization.md).

| Command | What it checks or runs |
| --- | --- |
| `python -m scripts.project doctor` | Native tools, resources, ports and both configured database roles. Run before starting the local servers. |
| `python -m scripts.project seed` | Stages the checked-in synthetic job with a source digest in `.cache/foundation`. |
| `python -m scripts.project worker` | Processes PostgreSQL document ingestion and hybrid index builds continuously. Apply migrations before startup. |
| `python -m scripts.project fixture-worker` | Processes the standalone synthetic job staged by `seed` and writes `.cache/foundation/report.json`. |
| `python -m scripts.project test` | Backend tests for the upload parser, foundation fixtures, API contracts and CLI dependency failures. |
| `python -m scripts.project smoke` | Checks native PostgreSQL migrations, role restrictions, sessions, ingestion and all three retrieval methods with real local MiniLM. Covers failed promotion and index lease recovery. |
| `npm test` | Isolated React component fixtures with mocked HTTP for connection, session and guarded route states. |
| `npm run build` | Strict TypeScript checks and a Vite build in `frontend/dist`. |
| `python -m scripts.project verify` | Runs backend, smoke and frontend checks, then drives the built app in Edge with a real API, worker and synthetic PostgreSQL rows. Covers upload, live progress, exact passage links, keyboard and mobile source navigation, unavailable passages, validation and workspace isolation. Saves private screenshots and a manifest under `.cache/verification`. |

Commands that require a service or dependency exit nonzero when it is unavailable. `verify` records failures and uses isolated HTTP ports. The fixture worker and migration tests use checked-in synthetic inputs. The readiness probe reads catalog metadata using the configured runtime role.

## Search indexed versions

Stage the pinned local files described in the [retrieval runbook](docs/retrieval.md). An owner or editor can queue a build for selected ready versions and poll its job to completion. An owner promotes the validated revision in one transaction. If validation or the transaction fails, the previous active revision stays searchable.

Active members can choose BM25, dense cosine or reciprocal-rank fusion (RRF) over explicit versions in one collection. Search defaults to the active revision and supports pinning an older revision while its requested sources remain readable. Each hit carries the version, section, anchor and source hash for exact passage inspection. Search checks the passage and citation location against the indexed artifact before returning results.

Index administration and search are available through the API. Saved search journeys, comparisons, generated responses, draft confirmation and evaluation execution belong to later milestones. Human review and the one-time holdout follow the [evaluation contract](ML_EVALUATION.md).

## Check upload parsing offline

`python -m unittest backend.tests.test_upload_parser -v` runs the synthetic HTML, Markdown and plain-text cases using Python alone. It verifies strict UTF-8, rejection of unsafe filenames and disguised binary files, and limits of 10 MiB per upload, 2 million extracted characters, 20,000 chunks and 60 seconds per parser subprocess. The parser accepts quarantined bytes and returns plain-text sections, anchors, chunks and source provenance. The [parser architecture](docs/architecture.md#e04-upload-parser) describes the handoff from quarantine and how to render the extracted text.

## Measure local CPU generation

Run `python -m scripts.project model-trial` after staging the two pinned artifacts from the [E08 Windows runbook](docs/model-trial.md). The command verifies SHA-256 hashes, launches one temporary CPU server on loopback, and records timing, working-set memory, and output checks from ten fixed synthetic prompts. It exits nonzero on a missing prerequisite or failed trial and saves a report with the observed blocker.

## Project documentation

- [Architecture](docs/architecture.md)
- [Native Windows setup and E00 inventory](docs/windows-setup.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest verification](docs/test-results.md)
