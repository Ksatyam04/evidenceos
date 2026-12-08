"""Rehearse a PostgreSQL restore of the synthetic browser workspace only."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from httpx import Client, HTTPError

from scripts.project import ProbeError, run_probe, tool_version
from scripts.workspace_checks import TENANT_A, TENANT_B, synthetic_id


def require(condition, assertion):
    if not condition:
        raise ProbeError(f"E13 restore assertion failed ({assertion})")


def bundle(db, schema, directory):
    """Restore schema, grants, sequence state and scoped data using native clients."""
    require(re.fullmatch(r"evidenceos_e03_[0-9a-f]{32}", schema), "disposable browser schema required")
    roles = db.execute("check restore migration role", db.owner, schema, """
        SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname = current_user;
    """)
    require(roles == ["t"], "migration role must respect row security")
    tenants = db.execute("check restore fixture tenants", db.owner, schema, """
        SET search_path TO :"target_schema", pg_temp;
        SELECT id FROM tenants ORDER BY id;
    """)
    require(tenants == sorted([TENANT_A, TENANT_B]), "expected two synthetic tenants")
    tables = db.execute("list restore fixture tables", db.owner, schema, """
        SELECT relname || '|' || relrowsecurity
        FROM pg_class JOIN pg_namespace ON relnamespace = pg_namespace.oid
        WHERE nspname = :'target_schema' AND relkind = 'r' ORDER BY relname;
    """)
    tenant_tables = [f"{schema}.{row.split('|')[0]}" for row in tables if row.endswith("|true")]
    require({"evidence_upload_bytes", "evidence_index_chunks", "tenant_events"} <=
            {table.split(".")[1] for table in tenant_tables}, "tenant-scoped upload, index and event data")
    tools = {name: Path(db.psql).with_name(name + ".exe") for name in ("pg_dump", "pg_restore")}
    versions = {name: tool_version(str(path), rf"{name} \(PostgreSQL\) (17\.\d+)")
                for name, path in tools.items()}
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PG")}
    env.update(db.owner, PGOPTIONS="-c lock_timeout=3000", PGCLIENTENCODING="UTF8")

    def native(step, argv, *, env=env):
        result = run_probe(argv, env=env, timeout=45)
        if result.returncode:
            raise ProbeError(f"E13 {step} failed (exit {result.returncode})")

    def snapshot():
        return db.execute("fingerprint restore fixture", db.owner, schema, r"""
            BEGIN READ ONLY;
            SET LOCAL search_path TO :"target_schema", pg_temp;
            SELECT format(
                'SET LOCAL app.tenant_id = %L; SELECT %L, count(*),
                    md5(coalesce(string_agg(row::text, '''' ORDER BY row::text), '''')) FROM %I AS row',
                scope.tenant, c.relname || scope.tenant, c.relname)
            FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
            CROSS JOIN (VALUES (''), (:'tenant_a'), (:'tenant_b')) AS scope(tenant)
            WHERE n.nspname = :'target_schema' AND c.relkind = 'r'
              AND c.relrowsecurity = (scope.tenant <> '')
            ORDER BY c.relname, scope.tenant
            \gexec
            SELECT 'tenant_events sequence', last_value, is_called FROM tenant_events_id_seq;
            COMMIT;
        """, tenant_a=TENANT_A, tenant_b=TENANT_B)

    before = snapshot()
    with TemporaryDirectory(prefix="restore-", dir=directory) as scratch:
        work = Path(scratch)
        ddl = work / "schema.dump"
        dump = [str(tools["pg_dump"]), "--no-password", "--schema", schema]
        native("schema backup", [*dump, "--schema-only", "--format=custom", "--file", str(ddl)])
        for section in ("pre-data", "post-data"):
            native(f"prepare {section} restore", [str(tools["pg_restore"]), "--section", section,
                   "--file", str(work / f"{section}.sql"), str(ddl)])
        data_dump = [*dump, "--data-only", "--inserts", "--enable-row-security"]
        globals_file = str(work / "global.sql")
        native("unscoped fixture data backup", [*data_dump, "--file", globals_file,
               *(f"--exclude-table-data={table}" for table in tenant_tables)])
        tenant_files = []
        for index, tenant in enumerate(tenants, start=1):
            tenant_file = str(work / f"tenant-{index}.sql")
            native(f"fixture tenant {index} backup", [*data_dump, "--file", tenant_file,
                   *(f"--table={table}" for table in tenant_tables)],
                   env=dict(env, PGOPTIONS=f"{env['PGOPTIONS']} -c app.tenant_id={tenant}"))
            tenant_files.append(tenant_file)

        db.execute("remove original synthetic schema for restore", db.owner, schema, """
            DROP SCHEMA :"target_schema" CASCADE;
        """)
        files = [str(work / "pre-data.sql"), globals_file, *tenant_files, str(work / "post-data.sql")]
        native("transactional fixture restore", [db.psql, "-X", "-w", "-q", "-v", "ON_ERROR_STOP=1",
               "--single-transaction", *(arg for file in files for arg in ("--file", file))])

    after = snapshot()
    require(before == after and len(after) > len(tables), "row fingerprints and event sequence match")
    return {"tables": len(tables), "tenant_scoped_tables": len(tenant_tables), "native_clients": versions}


def verify_restore(db, store, password, key, origin, directory):
    from scripts.foundation import check_health, live_api, live_ingestion_worker
    from scripts.research_checks import verify_browser_persistence

    started = monotonic()
    report = directory / "browser.json"
    recovered = bundle(db, store.schema, directory)
    verify_browser_persistence(db, store.schema, report)
    research = json.loads(report.read_text(encoding="utf-8"))["persisted_research"]

    def expect(response, status, assertion):
        require(response.status_code == status and response.headers.get("cache-control") == "no-store",
                f"{assertion}, expected HTTP {status}, got {response.status_code}")
        return response.json()

    try:
        with (live_api(store=store, origin=origin) as port,
              live_ingestion_worker(db, store.schema, restored_key=key),
              ExitStack() as clients):
            check_health(port, "ready")

            def sign_in(actor):
                client = clients.enter_context(Client(base_url=f"http://127.0.0.1:{port}/api/v1",
                    headers={"Origin": origin}, timeout=12, trust_env=False))
                token = expect(client.get("/auth/csrf?context=login"), 200, "login CSRF")["csrf_token"]
                expect(client.post("/auth/login", headers={"X-CSRF-Token": token},
                    json={"email": f"{actor}@example.com", "password": password}), 200, "restored sign-in")
                return client

            owner, viewer = sign_in("owner"), sign_in("viewer")
            tenant = f"/tenants/{TENANT_A}"
            query_path = f"{tenant}/queries/{research['query']}"
            saved = expect(owner.get(query_path), 200, "reopen restored evidence")
            require(saved["my_feedback"]["rating"] == "missing_evidence", "owner's saved feedback")
            require(expect(viewer.get(query_path), 200, "viewer reads restored evidence")["my_feedback"] is None,
                    "feedback remains private")
            expect(owner.get(query_path.replace(TENANT_A, TENANT_B)), 404, "cross-tenant evidence denied")
            hit = saved["evidence"][0]
            source_path = f"{tenant}/versions/{hit['document_version_id']}/source"
            source = expect(viewer.get(source_path), 200, "reopen exact restored source")["data"]
            require(any(section["id"] == hit["section_id"] and "ten minutes" in section["content"]
                        for section in source["sections"]), "exact cited section and text")
            comparison = expect(owner.get(f"{tenant}/comparisons/{research['comparison']}"), 200,
                                "reopen restored comparison")
            require(comparison["data"]["change_count"] == 4, "restored comparison changes")
            token = expect(owner.get("/auth/csrf"), 200, "upload CSRF")["csrf_token"]
            collection = f"{tenant}/collections/{synthetic_id('collection-a')}/documents"
            text = "A fresh synthetic note written after restoring the workspace."
            upload = expect(owner.post(collection, headers={"X-CSRF-Token": token,
                "Idempotency-Key": str(uuid4())}, files={"file": ("after-restore.txt", text, "text/plain")},
                data={"title": "Restore verification", "version_label": "v1", "rights_confirmed": "true",
                      "source_notice": "Original synthetic restore fixture."}), 202, "upload after restore")
            deadline = monotonic() + 15
            while True:
                job = expect(owner.get(f"{tenant}/jobs/{upload['job_id']}"), 200, "restored worker job")
                if job["status"] == "succeeded":
                    break
                require(monotonic() < deadline and job["status"] in {"queued", "running"},
                        "restored worker processed a fresh upload")
                sleep(0.25)
            fresh = expect(owner.get(f"{tenant}/versions/{upload['resource_id']}/source"), 200,
                           "source published after restore")["data"]
            require(fresh["sections"][0]["content"] == text, "fresh upload text")
    except HTTPError:
        raise ProbeError("E13 restore HTTP check could not reach the verification API") from None

    (directory / "restore.json").write_text(json.dumps({
        "scope": "two-tenant disposable synthetic schema",
        **recovered,
        "elapsed_seconds": round(monotonic() - started, 3),
        "checks": ["matching row fingerprints and event sequence", "restored sign-in and runtime grants",
                   "saved comparison, feedback privacy and exact cited source", "cross-tenant evidence denial",
                   "fresh upload succeeded using the restored worker key fingerprint"],
    }, indent=2) + "\n", encoding="utf-8")
    print("restore exited 0", flush=True)
