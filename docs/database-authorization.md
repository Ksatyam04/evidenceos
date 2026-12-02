# PostgreSQL migrations and tenant authorization

## Apply and check

Use the configured native `psql` and the existing PostgreSQL 17 service at `127.0.0.1:5433`. Keep the development migration and runtime URLs in the ignored `.env.local`.

| Command | Scope |
| --- | --- |
| `python -m scripts.project migrate` | Applies [0003](../migrations/0003_tenant_authorization.sql) to the verified shared and domain baseline in `evidenceos_dev.public`. The migration and its SHA-256 ledger entry commit together. A repeat checks the recorded checksum and reports `already-applied`. |
| `python -m scripts.project test-migrations` | Creates a randomly named schema, applies [shared core](../shared/core.sql) then [domain DDL](../schema.sql), seeds synthetic records and applies 0003. It opens a fresh connection with the actual runtime login for the assertions. It removes the test schema on exit. |
| `python -m scripts.project smoke` | Runs the E01 fixture and HTTP checks, followed by the same E02 integration check. `verify` runs smoke alongside the backend, frontend and browser checks. |

The configured migration login has database-level `CREATE` for schemas. The scratch schema has its own tables, sequences, functions and fixture rows. Each test connection uses an explicit search path containing the scratch schema and PostgreSQL's system schemas. The test creates no roles, uses no development tables and needs no database creation privilege. The migration runner passes credentials through the child process environment and reports curated errors.

## Database transaction interface

Future authenticated API operations should hash the opaque session cookie and use bound parameters to call `evidence_bind_tenant(session_hash, target_tenant)` at the start of a short read-committed transaction on the runtime connection. Continue only with the returned actor and role, and check the operation's required role and exact collection, document, version or index scope. On denial, return a generic authorization error and roll back. Keep the session hash out of response payloads and logs.

The binding function sets transaction-local context, and a restricted definer function resolves it against the session, user and membership tables in a fixed search path. A missing, expired or revoked session, disabled user or inactive membership denies access. The restrictive policy rechecks membership at statement time and combines with forced tenant RLS on the 30 shared and domain tables. Core and domain composite foreign keys prevent cross-tenant references independently of visibility. Transaction-local context clears on commit or rollback.

| Actor | Database operations granted in E02 |
| --- | --- |
| Viewer | Tenant-scoped reads of collections, documents, versions, sections, jobs, events, stored-file metadata, index metadata and cache pointers. Notifications are scoped to the current user. |
| Editor | Viewer access, plus creating collections as the authenticated actor and creating upload-document metadata for the tenant. |
| Owner | Editor access, plus updating collection name, description, source policy and soft-deletion state. |

Raw identity tables, model activation, note proposals, evaluation item contents and exposure history are withheld from the runtime login. Future features need their own scoped operations. The database gate provides the membership and tenant boundary. API handlers must still enforce CSRF, operation-specific authorization, source lifecycle and version scope before serving source bytes, cache payloads or saved evidence. Durable upload, retrieval, tool execution, confirmation and evaluation workflows have separate gates.

## Verification coverage

The synthetic suite uses two tenants and exercises owner, editor and viewer through direct logins with the configured non-owner PostgreSQL role. It checks forced RLS, absent and invalid context, tenant isolation across sources, jobs, events, index and cache records, own-inbox reads, role-specific writes, cross-tenant foreign-key rejection, expired and revoked sessions, membership removal after a successful bind, and context cleanup on commit and rollback. The shared and domain tables are seeded before 0003 so the suite also exercises existing rows through the upgrade.

On 2026-12-02, PostgreSQL 17.12 passed all nine runtime check groups and the isolated schema was removed. The development migration reported `applied` and then `already-applied` on retry. A separate read-only runtime connection confirmed the 30 installed membership policies, zero visible collections without session context, and withheld access to session, evaluation item and migration ledger tables.

The `verify` run started at 15:02:13 UTC and recorded exit code 0 for backend tests, smoke, frontend tests, frontend build and the browser check. Its local manifest is `.cache/verification/2026-12-02T1502-ofnrwehs/manifest.json`.
