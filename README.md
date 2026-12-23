# EvidenceOS

EvidenceOS is a local document research workspace. Owners and editors can upload and version documents, save cited searches, compare versions and leave private feedback. Active members can reopen shared results and inspect their exact source passages. The workspace currently provides retrieval using BM25, MiniLM cosine and reciprocal-rank fusion.

The [private Windows release candidate](docs/windows-release.md) packages the retrieval workflow. The working tree also supports opt-in, extractive local generation and confirmed draft notes. **Full AI evaluation is pending**.

## Live demo

[Open the interactive demo](https://ksatyam04.github.io/evidenceos/) · [Read the demo source](docs/demo-app.mjs)

Search two versions of a fictional manual and open the passage behind an answer. Try an unrelated question to see how the demo handles insufficient evidence. The browser demo uses keyword ranking and exact excerpts. The native setup below covers document versions, saved research, semantic retrieval, and hybrid search.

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

The migration runner applies versioned authorization, session, ingestion, retrieval, saved research, evaluation registry and generation changes to the existing baseline. It provisions a local worker key in the ignored `.cache/ingestion-worker.key`. Keep the key private and retain it across restarts. The worker uses the existing runtime login and the key to claim and transition jobs. Smoke uses disposable schemas and independently generated worker keys on the same PostgreSQL service. See the [database authorization runbook](docs/database-authorization.md).

| Command | What it checks or runs |
| --- | --- |
| `python -m scripts.project doctor` | Native tools, resources, ports and both configured database roles. Run before starting the local servers. |
| `python -m scripts.project seed` | Stages the checked-in synthetic job with a source digest in `.cache/foundation`. |
| `python -m scripts.project worker` | Processes PostgreSQL document ingestion and hybrid index builds continuously. Apply migrations before startup. |
| `python -m scripts.project fixture-worker` | Processes the standalone synthetic job staged by `seed` and writes `.cache/foundation/report.json`. |
| `python -m scripts.project test` | Backend tests for the upload parser, foundation fixtures, API contracts and CLI dependency failures. |
| `python -m scripts.project smoke` | Checks native PostgreSQL migrations, roles, sessions, ingestion, all three retrieval methods with real local MiniLM, saved research, feedback, source revocation and evaluation registry freeze and sealing. |
| `python -m scripts.project generation-check` | Exercises the real pinned local model, scoped citations and tools, and explicit note confirmation on original synthetic sources in a disposable PostgreSQL schema. Saves a private receipt under `.cache/generation-verification`. |
| `npm test` | Isolated React component fixtures with mocked HTTP for connection, session and guarded route states. |
| `npm run build` | Strict TypeScript checks and a Vite build in `frontend/dist`. |
| `python -m scripts.project verify` | Runs backend, smoke and frontend checks, then drives the built app in an installed Chromium browser with the real API, worker and a disposable PostgreSQL schema. Restores the synthetic schema and checks that a restarted API and worker can reopen evidence and accept a fresh upload. Saves private receipts and screenshots under `.cache/verification`. |
| `python -m scripts.windows_release` | Packages the private source candidate with a file manifest and archive SHA-256. See the [release runbook](docs/windows-release.md) for clean setup, included files and restore coverage. |

Commands that require a service or dependency exit nonzero when it is unavailable. `verify` records failures and uses isolated HTTP ports. The fixture worker and migration tests use checked-in synthetic inputs. The readiness probe reads catalog metadata using the configured runtime role.

## Save evidence and compare versions

Stage the pinned MiniLM files described in the [retrieval runbook](docs/retrieval.md). Open a collection or **Investigations**, then choose **New investigation**. Select a document and its ready versions. If the index list has no match, choose **Build index for selected versions** and wait for **Index ready**. The investigation selects the completed revision when it covers the current versions. Owner promotion through the API sets the collection default.

Enter a question, select hybrid, keyword or semantic retrieval, and choose **Save evidence search**. Reopen the result from the investigation history or its URL. **Open cited passage** resolves the exact section and version in the source reader. Editors and owners can save a rating and optional comment. Feedback stays private to the submitting account in the application and is stored separately from evaluation data.

Choose **Version comparisons** in an investigation or open it through **Change Reviews**. Select before and after versions of the same document and save the report. Review side-by-side excerpts and open the original passages for context. The report records added, removed and changed sections by stable anchor or unique matching heading.

## Generate a cited answer and review a draft

Stage the pinned Qwen and llama.cpp artifacts from the [CPU trial runbook](docs/model-trial.md). In the ignored `.env.local`, set `EVIDENCEOS_ENABLE_GENERATION=1`, `EVIDENCEOS_NOTE_ACTIVE_KEY=v1` and `EVIDENCEOS_NOTE_KEYS` to a JSON object mapping `v1` to a privately generated random key of at least 32 bytes encoded as hex. Keep signing keys in private configuration. Apply migration 0009 and restart the API. It starts the authenticated model on loopback port 8080 and checks the pinned artifacts and RAM budget. Retrieval works with generation disabled.

A collection owner can choose **Enable local generator for this collection** in an investigation. Select **Local cited answer** and ask a question about the pinned versions. The model selects an exact quotation or abstains. The selected passage opens in its immutable source version. To request a change note, select both ready versions, allow research tool calls and ask the model to search, compare and propose a note about a specific change. Inspect the saved tool trace and choose **Review exact draft**. Confirm only after reviewing the text, checklist and linked citations. The request saves a draft with the exact reviewed content and a single audit record.

The ten-minute proposal deadline stays fixed across reloads. To rotate keys, add the new version and switch the active key while keeping the referenced old versions available. Retain them through pending proposal expiry and the 24-hour confirmation replay window when old receipts must remain replayable. Product generation runs synchronously and selects one stored quotation or abstains. Run `python -m scripts.project generation-check` with the pinned artifacts staged and port 8080 free to verify citations, tool traces and confirmation using only synthetic data. Benchmark execution and holdout evaluation remain pending. See the [generation architecture](docs/architecture.md#e09-local-generation-and-draft-confirmation).

## Review evaluation candidates

Open **Evaluation Registry** to import a suite draft, inspect its exact passages in the source reader and approve or reject each revision as an owner or editor. Editing a question requires a new review. Owners can freeze a fully approved suite after confirming its manifest digest and recording an exposure disclosure. Final question text and labels are sealed in the registry after freeze. Evaluation execution and the one-time holdout reservation remain later milestones.

The original Rivermark synthetic manual and 60 candidates are ready to import from [the candidate fixture](data/fixtures/evaluation/candidates.json). They have a proposed 40 development and 20 final split and await human review. See the [registry runbook](docs/evaluation-registry.md) for binding the candidates to uploaded versions and preserving holdout eligibility.

## Check upload parsing offline

`python -m unittest backend.tests.test_upload_parser -v` runs the synthetic HTML, Markdown and plain-text cases using Python alone. It verifies strict UTF-8, rejection of unsafe filenames and disguised binary files, and limits of 10 MiB per upload, 2 million extracted characters, 20,000 chunks and 60 seconds per parser subprocess. The parser accepts quarantined bytes and returns plain-text sections, anchors, chunks and source provenance. The [parser architecture](docs/architecture.md#e04-upload-parser) describes the handoff from quarantine and how to render the extracted text.

## Measure local CPU generation

Run `python -m scripts.project model-trial` after staging the two pinned artifacts from the [E08 Windows runbook](docs/model-trial.md). The command verifies SHA-256 hashes, launches one temporary CPU server on loopback, and records timing, working-set memory, and output checks from ten fixed synthetic prompts. It exits nonzero on a missing prerequisite or failed trial and saves a report with the observed blocker.

## Project documentation

- [Architecture](docs/architecture.md)
- [Native Windows setup and E00 inventory](docs/windows-setup.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Windows release and verification](docs/windows-release.md)
