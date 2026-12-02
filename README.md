# EvidenceOS

EvidenceOS is a local evidence workspace under development. The foundation runs a synthetic fixture workflow and displays live API and PostgreSQL readiness. The PostgreSQL schema now enforces tenant membership and role boundaries for the database operations available to the runtime role.

## Run locally on Windows

Use Python 3.12, Node 24 and the existing native PostgreSQL 17 service at `127.0.0.1:5433`. Keep the existing `DATABASE_URL` and `MIGRATION_DATABASE_URL` in `.env.local`. The frontend reads readiness over the local API. See the [Windows setup notes](docs/windows-setup.md) for configuration and dependency setup.

From the project directory, run the API and frontend in separate terminals.

~~~powershell
python -m scripts.project serve
~~~

~~~powershell
npm.cmd run dev
~~~

Open `http://127.0.0.1:5104` and use **Check connection** to refresh readiness. FastAPI listens at `http://127.0.0.1:8104`.

## Migrate and verify

Run `python -m scripts.project migrate` to apply the pending authorization migration to the existing development baseline. Run `python -m scripts.project test-migrations` to apply shared core, domain and authorization migrations from scratch in a disposable schema and check access through the configured runtime login. See the [database authorization runbook](docs/database-authorization.md).

| Command | What it checks or runs |
| --- | --- |
| `python -m scripts.project doctor` | Native tools, resources, ports and both configured database roles. Run before starting the local servers. |
| `python -m scripts.project seed` | Stages the checked-in synthetic job with a source digest in `.cache/foundation`. |
| `python -m scripts.project worker` | Processes that fixture job once and writes the expected and observed results to `.cache/foundation/report.json`. Run `seed` first. |
| `python -m scripts.project test` | Backend tests for the bounded upload parser, foundation fixtures, shared health API contract and CLI failures when `psql` is unavailable. |
| `python -m scripts.project smoke` | Checks fixtures, live HTTP liveness and readiness, and fresh PostgreSQL migrations with two tenants and all three membership roles. |
| `npm test` | React tests for connection status, failure and retry. |
| `npm run build` | Strict TypeScript checks and a Vite build in `frontend/dist`. |
| `python -m scripts.project verify` | Runs backend, smoke, frontend and built-browser checks and saves the isolated build, browser artifacts and manifest under `.cache/verification`. Requires the local database and an installed Microsoft Edge or compatible Chromium executable. |

Commands that require a service or dependency exit nonzero when it is unavailable. `verify` records failures and uses isolated HTTP ports. The fixture worker and migration tests use checked-in synthetic inputs. The readiness probe reads catalog metadata using the configured runtime role.

The HTTP API currently serves health and OpenAPI. Cookie sessions, authenticated routes, the durable worker, ingestion, retrieval, generation and evaluation are separate milestones. Human review and the one-time holdout are governed by the [evaluation contract](ML_EVALUATION.md).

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
