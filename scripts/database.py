"""Apply and verify EvidenceOS SQL on the configured native PostgreSQL service."""

from hashlib import sha256
import os
import re
from secrets import token_urlsafe
import shutil
import sys
from uuid import uuid4

from scripts.project import (
    ROOT, ProbeError, database_connection, database_settings, inventory_database, run_probe,
)


VERSION = "0003_tenant_authorization"
VERSIONS = (VERSION, "0004_workspace_sessions", "0005_document_ingestion", "0006_hybrid_retrieval",
            "0007_saved_investigations", "0008_evaluation_registry", "0009_generation_notes")
WORKER_KEY_FILE = ROOT / ".cache" / "ingestion-worker.key"
FIXTURES = "backend/tests/fixtures/database"
BASELINE = ("shared/core.sql", "schema.sql")

MIGRATE = rf"""
BEGIN;
SET LOCAL search_path TO :"target_schema", pg_temp;
SELECT pg_advisory_xact_lock(hashtextextended('EvidenceOS migrations ' || :'target_schema', 0));
CREATE TABLE IF NOT EXISTS evidence_schema_migrations (
    version text PRIMARY KEY,
    checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{{64}}$'),
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
SELECT EXISTS (
    SELECT 1 FROM evidence_schema_migrations WHERE version = :'version'
) AS applied,
NOT EXISTS (
    SELECT 1 FROM evidence_schema_migrations WHERE version = :'version' AND checksum <> :'checksum'
) AS checksum_matches
\gset
\if :checksum_matches
\else
DO $$ BEGIN RAISE EXCEPTION 'applied migration checksum differs'; END $$;
\endif
\if :applied
\echo already-applied
\else
REVOKE ALL ON TABLE evidence_schema_migrations FROM PUBLIC, :"runtime_role";
\i :migration_file
INSERT INTO evidence_schema_migrations (version, checksum) VALUES (:'version', :'checksum');
\echo applied
\endif
COMMIT;
"""


class Database:
    def __init__(self):
        self.psql = shutil.which("psql.exe")
        if self.psql is None:
            raise ProbeError("configured psql unavailable on PATH")
        settings = database_settings()
        self.owner = database_connection(settings.get("MIGRATION_DATABASE_URL", ""))
        self.runtime = database_connection(settings.get("DATABASE_URL", ""))
        self.version = self.check_service()

    @staticmethod
    def check_service():
        status, failures = inventory_database()
        if failures:
            raise ProbeError("configured PostgreSQL prerequisite failed: " + "; ".join(failures))
        return status["DATABASE_URL"]["server_version_num"]

    def execute(self, step, connection, schema, sql, **variables):
        env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PG")}
        env.update(connection, PGOPTIONS="-c lock_timeout=3000 -c statement_timeout=15000",
                   PGCLIENTENCODING="UTF8")
        params = {
            "target_schema": schema,
            "migration_role": self.owner["PGUSER"],
            "runtime_role": self.runtime["PGUSER"],
            **variables,
        }
        argv = [self.psql, "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose"]
        bindings = []
        for name, value in params.items():
            key = f"EVIDENCEOS_SQL_{name}"
            env[key] = str(value)
            bindings.append(f"\\getenv {name} {key}")
        result = run_probe(argv, env=env, input_text="\n".join([*bindings, sql]), timeout=30)
        if result.returncode:
            # Keep raw database errors and any data bound to SQL out of logs.
            assertion = re.search(r"\bE0[25] assertion: ([a-z0-9_]+)\b", result.stderr)
            detail = f", assertion {assertion[1]}" if assertion else ""
            location = re.search(r"psql:[^\r\n]*?:(\d+): ERROR:\s+([0-9A-Z]{5}):", result.stderr)
            if location:
                detail += f", SQLSTATE {location[2]} at script line {location[1]}"
            if "applied migration checksum differs" in result.stderr:
                detail = ", applied migration checksum differs"
            raise ProbeError(f"{step} failed (psql exit {result.returncode}{detail})")
        return result.stdout.splitlines()

    def migrate(self, schema, version=VERSION):
        path = f"migrations/{version}.sql"
        checksum = sha256((ROOT / path).read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        lines = self.execute(version, self.owner, schema, MIGRATE, version=version,
                             checksum=checksum, migration_file=path)
        states = set(lines) & {"applied", "already-applied"}
        if len(states) != 1:
            raise ProbeError("migration returned an unexpected result")
        return states.pop()

    def provision_ingestion_worker(self, schema, key):
        fingerprint = sha256(key.encode("ascii")).hexdigest()
        lines = self.execute("provision ingestion worker", self.owner, schema, """
            BEGIN;
            SET LOCAL search_path TO :"target_schema", pg_temp;
            INSERT INTO evidence_ingestion_worker_key (key_sha256) VALUES (:'fingerprint')
            ON CONFLICT DO NOTHING;
            SELECT EXISTS (SELECT FROM evidence_ingestion_worker_key WHERE key_sha256 = :'fingerprint');
            COMMIT;
        """, fingerprint=fingerprint)
        if lines != ["t"]:
            raise ProbeError("ingestion worker key differs from the configured database")


def local_worker_key(*, create=False):
    if create:
        WORKER_KEY_FILE.parent.mkdir(exist_ok=True)
        try:
            with WORKER_KEY_FILE.open("x", encoding="ascii") as file:
                file.write(token_urlsafe(32))
        except FileExistsError:
            pass
    try:
        key = WORKER_KEY_FILE.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        raise ProbeError("local ingestion worker key unavailable; run migrate before starting the worker") from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
        raise ProbeError("local ingestion worker key is invalid")
    return key


def test_migrations(db):
    schema = f"evidenceos_e02_{uuid4().hex}"
    # This role can CREATE schemas but cannot CREATE databases. Confine all test
    # objects to this new schema, with no existing schema on its search path.
    db.execute("create isolated schema", db.owner, schema, 'CREATE SCHEMA :"target_schema";')
    try:
        paths = (*BASELINE, f"{FIXTURES}/seed.sql")
        setup = 'SET search_path TO :"target_schema", pg_temp;\n'
        setup += "\n".join(rf"\i {path}" for path in paths)
        db.execute("fresh core, domain and synthetic data", db.owner, schema, setup)
        if db.migrate(schema) != "applied" or db.migrate(schema) != "already-applied":
            raise ProbeError("versioned migration did not apply once")
        runtime_checks = rf"""
SET search_path TO :"target_schema", pg_temp;
SELECT set_config('app.test_runtime_role', :'runtime_role', false),
       set_config('app.test_migration_role', :'migration_role', false);
\i {FIXTURES}/runtime.sql
"""
        lines = db.execute("runtime-role authorization", db.runtime, schema, runtime_checks)
        groups = [line.removeprefix("E02 passed ") for line in lines if line.startswith("E02 passed ")]
        if groups != [
            "runtime identity and grants", "missing and invalid authorization",
            "two-tenant isolation", "viewer denials", "editor boundaries", "owner settings",
            "session and membership revocation", "transaction context reset",
        ]:
            raise ProbeError("runtime-role assertions did not finish")
        db.execute("revoke synthetic editor membership", db.owner, schema, """
SET search_path TO :"target_schema", pg_temp;
UPDATE memberships SET active = false
WHERE tenant_id = md5('tenant-a')::uuid AND user_id = md5('user-editor')::uuid;
""")
        db.execute("recheck existing session after revocation", db.runtime, schema, """
SET search_path TO :"target_schema", pg_temp;
BEGIN;
SELECT expect_e02(
  $$SELECT * FROM evidence_bind_tenant(repeat('2',64), md5('tenant-a')::uuid)$$,
  '42501', 'valid_session_after_membership_revocation');
SELECT set_config('app.session_hash', repeat('2',64), true),
       set_config('app.tenant_id', md5('tenant-a')::uuid::text, true);
SELECT check_e02((SELECT count(*) = 0 FROM evidence_cache_entries), 'cache_after_membership_revocation');
ROLLBACK;
""")
        groups.append("existing session denied after membership revocation")
    finally:
        # The identifier is generated here and only reaches this block after
        # successful creation. An existing database or schema is never dropped.
        db.execute("remove isolated schema", db.owner, schema, 'DROP SCHEMA :"target_schema" CASCADE;')
    print(f"PostgreSQL {db.version}: fresh shared/domain migration and {VERSION} applied; retry was a no-op.")
    for group in groups:
        print(f"Runtime role passed: {group}.")
    print("Disposable test schema removed.")


def run(command):
    try:
        db = Database()
        if command == "test-migrations":
            test_migrations(db)
        else:
            for version in VERSIONS:
                state = db.migrate("public", version)
                print(f"PostgreSQL {db.version}: development {version} {state}.")
            db.provision_ingestion_worker("public", local_worker_key(create=True))
        return 0
    except (OSError, ProbeError) as exc:
        detail = str(exc) if isinstance(exc, ProbeError) else "migration artifact unavailable"
        print(f"{command} failed ({detail}).", file=sys.stderr)
        return 1
