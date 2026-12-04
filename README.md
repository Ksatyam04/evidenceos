# EvidenceOS

EvidenceOS is a local document research workspace under development. Sign in to browse PostgreSQL-backed collections, investigation titles and evaluation suite metadata for your active workspace. The interface includes workspace switching, role-aware settings, and a live connection page.

## Run locally on Windows

Use Python 3.12, Node 24 and the existing native PostgreSQL 17 service at `127.0.0.1:5433`. Keep the existing `DATABASE_URL` and `MIGRATION_DATABASE_URL` in `.env.local`. Install the pinned project dependencies and apply pending migrations. See the [Windows setup notes](docs/windows-setup.md).

From the project directory, apply the migrations. If you need a new local account and workspace, run the interactive provisioning command. It asks for a new password with hidden input and creates the account and its workspace together.

~~~powershell
python -m scripts.project migrate
python -m scripts.project provision-local
~~~

Run the API and frontend in separate terminals.

~~~powershell
python -m scripts.project serve
~~~

~~~powershell
npm.cmd run dev
~~~

Open `http://127.0.0.1:5104` and sign in. Use the header’s connection link to check API and database readiness. FastAPI listens at `http://127.0.0.1:8104`. Choose a workspace to switch tenant scope while staying in the current section. The current workspace and section are encoded in the route, so a reload checks the session before showing protected records. If the browser loses its connection, the header rechecks readiness and failed list requests offer a retry.

## Migrate and verify

The migration runner applies versioned authorization and session changes to the existing baseline. The migration and smoke checks build disposable schemas on the same service and use the configured non-owner runtime login. See the [database authorization runbook](docs/database-authorization.md).

| Command | What it checks or runs |
| --- | --- |
| `python -m scripts.project doctor` | Native tools, resources, ports and both configured database roles. Run before starting the local servers. |
| `python -m scripts.project seed` | Stages the checked-in synthetic job with a source digest in `.cache/foundation`. |
| `python -m scripts.project worker` | Processes that fixture job once and writes the expected and observed results to `.cache/foundation/report.json`. Run `seed` first. |
| `python -m scripts.project test` | Backend tests for the upload parser, foundation fixtures, API contracts and CLI dependency failures. |
| `python -m scripts.project smoke` | Checks fixture processing, PostgreSQL migrations and role restrictions, and live HTTP session, CSRF and workspace behavior. |
| `npm test` | Isolated React component fixtures with mocked HTTP for connection, session and guarded route states. |
| `npm run build` | Strict TypeScript checks and a Vite build in `frontend/dist`. |
| `python -m scripts.project verify` | Runs backend, smoke and frontend checks, then drives the built app in Edge against FastAPI and synthetic PostgreSQL rows. Covers keyboard navigation, session checks, tenant switching and recovery from browser offline mode. Saves a private build, screenshots and manifest under `.cache/verification`. |

Commands that require a service or dependency exit nonzero when it is unavailable. `verify` records failures and uses isolated HTTP ports. The fixture worker and migration tests use checked-in synthetic inputs. The readiness probe reads catalog metadata using the configured runtime role.

This slice supports sign-in, sign-out and browsing authorized workspace metadata. Change Reviews identifies unavailable version comparisons. Settings shows current access. Upload and indexing, new investigation workflows, generated responses, draft confirmation and evaluation execution are later milestones. Human review and the one-time holdout remain governed by the [evaluation contract](ML_EVALUATION.md).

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
