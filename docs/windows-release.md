# Windows release candidate

**Partial LLM coverage.** This release runs document ingestion, version-scoped BM25, MiniLM cosine and hybrid retrieval, exact citations, saved comparisons and the evaluation registry. A search returns ranked passages or an empty evidence state. Requests for generated answers return `model_unavailable`. Controlled model tools, draft-note confirmation, benchmark execution and the one-time final evaluation remain outside this release. The synthetic candidate suite awaits human review.

## Build and reproduce locally

From the source checkout, run with the installed Python 3.12 executable:

~~~powershell
python -m scripts.windows_release
~~~

The command prints a private ZIP path under `.cache/windows-release` and its SHA-256. The archive contains source, dependency specifications, migrations, documentation, original synthetic fixtures, and a per-file SHA-256 manifest. It excludes private configuration, repository history, database backups, user uploads, model files, review records, logs and screenshots. Keep the ZIP and all verification artifacts internal.

Extract the ZIP into a new short local directory and follow the [native setup](windows-setup.md). For the release rehearsal, copy only the existing local database settings and stage the two separately obtained, hash-pinned MiniLM assets described in the [retrieval runbook](retrieval.md). Install Python and Node dependencies inside the extracted tree. Use the PostgreSQL 17 client tools from the same installation as the configured `psql.exe`, and an installed Chromium browser. From the extracted directory run:

~~~powershell
python -m scripts.project doctor
python -m scripts.project seed
python -m scripts.project fixture-worker
python -m scripts.project verify
~~~

`verify` applies the shared core, domain schema and versioned migrations to fresh disposable schemas on the existing PostgreSQL service. It tests the built React app, FastAPI and worker on isolated loopback ports. The readiness probe also checks the configured runtime connection to the development database. The rehearsal requires the existing service and roles and leaves the development schema and data alone. For normal use against the configured development baseline, follow the migration and server startup steps in the [native setup](windows-setup.md).

## Fresh-document demo

In a local workspace, create or open a collection. Upload a new original Markdown file such as `dispatch.md` with a heading **Verification window** and the line “Allow ten minutes to acknowledge the sample dispatch.” Confirm processing rights and enter a source notice. Wait for ingestion to finish and open the source. Upload a revised version with the same heading and a different procedure.

Create an investigation, select the first version, and build its index. Save a hybrid search about the verification window. Open its exact cited passage, reload, and reopen the saved result. Select the second version, build its index, and repeat the search to inspect the revised evidence. Compare both versions and reopen the saved comparison. A keyword search for a unique term absent from the selected version shows the empty evidence state. A viewer can read permitted evidence. A citation opened under the other synthetic tenant is unavailable in verification.

The automated demo uploads HTML followed by Markdown, records ingestion and index completion, and verifies the saved research rows in PostgreSQL. Its receipt and desktop/mobile screenshots are under the private `.cache/verification` run directory. The browser exercise uses an original synthetic document and an unrelated synthetic evaluation draft. The smoke suite separately checks parser rejection, lease recovery, source/cache revocation and evaluation registry sealing.

## Restoration rehearsal

After the browser journey finishes, `verify` stops the disposable API and worker and archives only the synthetic schema. The native PostgreSQL clients capture definitions and grants, shared fixture data and tenant-owned rows under each fixture tenant's row-security context. The test recreates that same disposable namespace in one restore transaction, compares table fingerprints and the event sequence, and rechecks saved research in PostgreSQL. A restarted API signs in with the restored accounts, reopens the exact citation and comparison, checks feedback privacy and cross-tenant denial, and runs a new upload through the restarted worker with its original synthetic key. `restore.json` records the result. The temporary database archives are removed locally.

The current ingestion path keeps source bytes, parsed text and derived index artifacts in PostgreSQL. A real local recovery also depends on the separately protected database configuration, matching worker key and pinned model files. The rehearsal covers a stopped local fixture on the same PG17 service with the same roles. Live-system backup, cross-host or disaster recovery, retention and recovery timings for a real corpus require separate verification. Archived data retains its original sensitivity after a live version is hidden or deleted. Keep real backup storage and any retention or deletion policy private and managed separately.
