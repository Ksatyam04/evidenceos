# Native Windows setup

For the source archive, clean extraction, demo and restore instructions, see the [Windows release candidate](windows-release.md).

E00 inventory recorded on 2026-12-01 IST against the checkout at bb6e9aa and the existing native PostgreSQL service.

## Verified resources

| Item | Observed |
| --- | --- |
| Operating system | Windows 11 Home Single Language x64, build 26300. Windows PowerShell 5.1.26100.10068. |
| Application runtimes | 64-bit Python 3.12.10 on PATH, pip 25.0.1 and importable venv. The default py launcher selects Python 3.14.6, while py -3.12 selects 3.12.10. Node 24.18.0 and npm 11.16.0. |
| Development tools | Git 2.50.0.windows.2, Codex CLI 0.172.0, psql and pg_isready 17.12. The psql executable on PATH resolved to C:\Program Files\PostgreSQL\17\bin\psql.exe. |
| CPU and memory | Intel Core i5-11300H, 4 physical cores and 8 logical processors. Windows reported 7.75 GiB of visible RAM and 0.89 GiB available in the recorded doctor run. |
| Graphics | Intel Iris Xe and NVIDIA GTX 1650 detected. nvidia-smi reported 4,096 MiB of NVIDIA VRAM, 3,935 MiB free and driver 621.40. GPU inference compatibility is unverified. |
| Workspace disk | D: had 726.14 GiB free. RAM, VRAM, disk and port observations are point-in-time. |
| Local generation | At E00, neither llama-server.exe nor llama-cli.exe was on PATH. The optional E09 adapter starts the separately staged, pinned runtime. See the [CPU trial runbook](model-trial.md) for measured runs and resource limits. |

## Ports and database

| Port | Intended use | Verified state |
| --- | --- | --- |
| 5104 | Vite development UI | No listener found and exclusive IPv4 loopback bind succeeded. |
| 8104 | FastAPI | No listener found and exclusive IPv4 loopback bind succeeded. |
| 8080 | Optional llama.cpp adapter | No listener found and exclusive IPv4 loopback bind succeeded. |
| 5433 | Native PostgreSQL | The postgresql-x64-17 service was running. pg_isready returned 0 on loopback. The postgres process listens on both 0.0.0.0 and ::. |
| 5432 | Default PostgreSQL port | No listener found. pg_isready returned 2 on loopback. |

Use 127.0.0.1:5433 and the existing evidenceos_dev database. Both configured roles authenticated to PostgreSQL 17.12 and returned catalog data in read-only transactions. The migration role owns the database and can create schemas. The separate runtime role has USAGE on public and owns zero public tables. It has neither SUPERUSER nor BYPASSRLS and cannot SET ROLE to the database owner. At the E00 inventory it had SELECT on zero public tables. E02 installed explicit runtime grants and tested fresh migrations and tenant policy behavior separately. See the [E02 runbook](database-authorization.md).

Keep all application connections on loopback. The shared PostgreSQL service has wildcard listeners, so its listener configuration differs from the intended loopback-only deployment. Firewall and remote reachability were outside this inventory. Any change to that shared service needs separate coordination.

## Reproduce the check

From the project directory in PowerShell:

~~~powershell
& (Get-Command python.exe).Source -m scripts.project doctor
~~~

Keep DATABASE_URL and MIGRATION_DATABASE_URL in the ignored .env.local. The doctor accepts plain or quoted PostgreSQL URIs for the existing local target with credentials percent-encoded as needed and no URI options. It passes credentials only in psql's child environment, disables psql startup scripts and interactive password prompts, and reports curated metadata or errors. Missing or inaccessible required dependencies, a web or API bind conflict and failed database probes produce a nonzero exit. The optional model-port conflict is a warning.

## Zero-spend setup decisions

- Use native Python 3.12 and Node 24. Use the existing PostgreSQL instance and separate migration/runtime roles. Redis, Docker, WSL and hosted services are optional for local development.
- Apply pending migrations to the existing baseline with `python -m scripts.project migrate`. The migration check uses a dedicated schema on the same PostgreSQL service because the migration role can create schemas.
- Start the E08 llama.cpp trial on the existing CPU after E01. Recheck free RAM before loading the pinned Qwen3-1.7B Q8_0 candidate, bound context and concurrency, and record real peak RAM, latency and artifact revisions. Low available RAM makes fit and performance uncertain. The optional model adapter stays on loopback and the trial has no paid fallback.
- Use synthetic fixtures initially. Retain the applicable PostgreSQL source notices and record pinned model/runtime revisions, licenses and hashes when acquired. Keep uploaded data, model weights, credentials and raw logs private. Gold labels require actual human review, development drives all selection, and the final holdout is unsealed once after configuration lock. See [source notices](../shared/SOURCES.md) and the [evaluation contract](../ML_EVALUATION.md).

## Run EvidenceOS

Set up dependencies in the project directory if its virtual environment or npm modules are missing.

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --cache-dir .cache/pip -r backend/requirements.txt
.\.venv\Scripts\python.exe -m pip check
npm.cmd ci --cache .cache/npm
~~~

Use `python -m scripts.project` with Python 3.12. Commands that need application libraries use `.venv` automatically when launched with the system interpreter. You can also run `.\.venv\Scripts\python.exe -m scripts.project` directly. Use `npm.cmd` if PowerShell selects a restricted npm wrapper.

After dependency installation, run `python -m scripts.project migrate` to bring the existing database baseline through migration 0009 and provision the private local worker key. Retain `.cache/ingestion-worker.key` when clearing local verification or build artifacts. Use `python -m scripts.project provision-local` if you need a new workspace account. Start the API with `python -m scripts.project serve`, the worker with `python -m scripts.project worker` and Vite with `npm.cmd run dev`. Open `http://127.0.0.1:5104` for the same-origin session and upload checks. The [README](../README.md#generate-a-cited-answer-and-review-a-draft) describes optional generation startup.

Stage the two pinned MiniLM files before running smoke or verification. See the [retrieval runbook](retrieval.md). Run `python -m scripts.project verify` with the existing PostgreSQL service reachable and the local configuration readable. It uses the installed Microsoft Edge by default. Set `EVIDENCEOS_BROWSER_EXECUTABLE` to an existing compatible Chromium executable if needed. Each run uses an isolated browser profile and build directory under the project cache.

The browser check builds separate indexes for the two versions it uploads, then saves and reopens a cited result from each version, a comparison and private feedback. The verifier checks the corresponding PostgreSQL rows and records the results in `browser.json` beside the private screenshots. It then uses `pg_dump.exe` and `pg_restore.exe` beside the configured `psql.exe` for the synthetic restore rehearsal. Keep all three client tools on the PostgreSQL 17 release line. See `restore.json` and `manifest.json` in the same private run directory.

`serve` validates the runtime database prerequisite before starting. A port conflict, unreadable `.env.local`, missing `psql` or failed database connection produces an explicit nonzero exit for the dependent command. Smoke and browser verification use ephemeral loopback ports and require schema creation through the migration login. Every fixture uses a disposable schema in the existing database.
