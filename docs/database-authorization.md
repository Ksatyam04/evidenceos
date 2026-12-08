# PostgreSQL migrations and tenant authorization

## Apply and check

Use the configured native `psql` and the existing PostgreSQL 17 service at `127.0.0.1:5433`. Keep the development migration and runtime URLs in the ignored `.env.local`.

| Command | Scope |
| --- | --- |
| `python -m scripts.project migrate` | Applies [0003 through 0008](../migrations) to the verified shared and domain baseline in `evidenceos_dev.public`. Each migration and its SHA-256 ledger entry commit together. A repeat checks the recorded checksum and reports `already-applied`. |
| `python -m scripts.project test-migrations` | Creates a randomly named schema, applies [shared core](../shared/core.sql) then [domain DDL](../schema.sql), seeds synthetic records and applies 0003. It opens a fresh connection with the actual runtime login for the assertions. It removes the test schema on exit. |
| `python -m scripts.project smoke` | Runs baseline role tests, HTTP authentication and isolated ingestion, retrieval, research and registry checks through migration 0008. |

The configured migration login has database-level `CREATE` for schemas. The scratch schema has its own tables, sequences, functions and fixture rows. Each test connection uses an explicit search path containing the scratch schema and PostgreSQL's system schemas. The test creates no roles, uses no development tables and needs no database creation privilege. The migration runner passes credentials through the child process environment and reports curated errors.

## Database transaction interface

The list API hashes the opaque session cookie and binds it through `evidence_bind_tenant(session_hash, target_tenant)` at the start of a read-only transaction on the runtime connection. It returns a generic not-found response for inaccessible tenants. Future versioned operations also need to check the operation's role and exact collection, document, version or index scope. Session hashes stay out of responses and application logs.

The binding function sets transaction-local context, and a restricted definer function resolves it against the session, user and membership tables in a fixed search path. A missing, expired or revoked session, disabled user or inactive membership denies access. The restrictive policy rechecks membership at statement time and combines with forced tenant RLS on the 30 shared and domain tables. Core and domain composite foreign keys prevent cross-tenant references independently of visibility. Transaction-local context clears on commit or rollback.

| Actor | Database operations granted in E02 |
| --- | --- |
| Viewer | Tenant-scoped reads of collections, documents, versions, sections, jobs, events, stored-file metadata, index metadata and cache pointers. Notifications are scoped to the current user. |
| Editor | Viewer access, plus creating collections as the authenticated actor and creating upload-document metadata for the tenant. |
| Owner | Editor access, plus updating collection name, description, source policy and soft-deletion state. |

Raw identity tables, model activation, note proposals, evaluation item contents and exposure history are withheld from the runtime login. The database gate provides the membership and tenant boundary. API handlers also enforce CSRF, operation-specific authorization, source lifecycle and version scope.

Migration 0004 adds narrowly granted identity functions for issuing and consuming a pre-auth challenge, reading a current session, and revoking it. The runtime role cannot read password verifiers or issue a session without the credential proof and a current challenge. Workspace grants add investigation titles and suite metadata behind the existing tenant and membership policies; evaluation items and review records stay outside those grants.

Migration 0005 adds the private quarantine table and a composite tenant binding from the shared job to the domain version. The runtime role can call the upload and cancellation functions, which recheck the session, CSRF hash and active owner or editor membership inside the mutation. It has no direct grants for raw upload bytes, key material or job updates. The local worker uses the runtime login and the private key provisioned by `migrate` in `.cache/ingestion-worker.key`. PostgreSQL stores the SHA-256 digest and requires the key on each worker call. The narrowly granted functions restrict processing to jobs whose requester and source remain eligible. The migration command reuses the local key on repeat runs and rejects a mismatch with the enrolled digest. Keep a private copy of the key with local operations configuration. See the [ingestion architecture](architecture.md#e05-durable-ingestion).

Migration 0008 grants the runtime login the evaluation entry points for authorized reads and mutations. Direct access to item labels, review records, family mappings, manifest previews at the SQL helper level and freeze state updates remains withheld. The smoke test uses the runtime login to check those grants independently of HTTP.

## Verification coverage

The synthetic suite uses two tenants and exercises owner, editor and viewer through direct logins with the configured non-owner PostgreSQL role. It checks forced RLS, absent and invalid context, tenant isolation across sources, jobs, events, index and cache records, own-inbox reads, role-specific writes, cross-tenant foreign-key rejection, expired and revoked sessions, membership removal after a successful bind, and context cleanup on commit and rollback. The shared and domain tables are seeded before 0003 so the suite also exercises existing rows through the upgrade.

On 2026-12-02, PostgreSQL 17.12 passed all nine runtime check groups and the isolated schema was removed. The development migration reported `applied` and then `already-applied` on retry. A separate read-only runtime connection confirmed the 30 installed membership policies, zero visible collections without session context, and withheld access to session, evaluation item and migration ledger tables.

The `verify` run started at 15:02:13 UTC and recorded exit code 0 for backend tests, smoke, frontend tests, frontend build and the browser check. Its local manifest is `.cache/verification/2026-12-02T1502-ofnrwehs/manifest.json`.
