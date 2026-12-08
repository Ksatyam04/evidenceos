"""Verify E03 against isolated data using the real native runtime login."""

from contextlib import contextmanager
from hashlib import md5
import secrets
from uuid import UUID, uuid4

from httpx import Client

from backend.app.workspace import PREAUTH, SESSION, WorkspaceStore, proof
from scripts.database import BASELINE, FIXTURES, VERSIONS, Database
from scripts.project import ProbeError
from scripts.workspace_accounts import provision_account


def synthetic_id(label):
    return str(UUID(md5(label.encode(), usedforsecurity=False).hexdigest()))


TENANT_A = synthetic_id("tenant-a")
TENANT_B = synthetic_id("tenant-b")


@contextmanager
def workspace_fixture():
    db = Database()
    schema = f"evidenceos_e03_{uuid4().hex}"
    password = secrets.token_urlsafe(24)
    verifier = proof(password)
    db.execute("create E03 test schema", db.owner, schema, 'CREATE SCHEMA :"target_schema";')
    try:
        paths = (*BASELINE, f"{FIXTURES}/seed.sql")
        db.execute("install E03 baseline and fixture", db.owner, schema,
                   'SET search_path TO :"target_schema", pg_temp;\n' +
                   "\n".join(rf"\i {path}" for path in paths))
        for version in VERSIONS:
            if db.migrate(schema, version) != "applied" or db.migrate(schema, version) != "already-applied":
                raise ProbeError(f"{version} did not apply once in the E03 schema")
        # The generated PHC verifier contains only ASCII letters, digits and
        # Argon2's $,+/= punctuation. No real user credentials enter this schema.
        db.execute("seed E03 workspace states", db.owner, schema, f"""
            SET search_path TO :"target_schema", pg_temp;
            BEGIN;
            UPDATE users SET password_hash = '{verifier}'
            WHERE email IN ('owner@example.com', 'editor@example.com', 'viewer@example.com',
                            'inactive@example.com', 'disabled@example.com');
            INSERT INTO memberships (tenant_id, user_id, role)
            VALUES (md5('tenant-b')::uuid, md5('user-owner')::uuid, 'viewer');
            SELECT set_config('app.tenant_id', md5('tenant-a')::uuid::text, true);
            UPDATE evidence_collections SET description = 'Original synthetic source material.'
              WHERE id = md5('collection-a')::uuid;
            INSERT INTO evidence_collections (tenant_id, name, description, created_by)
            VALUES (md5('tenant-a')::uuid, 'Reference notes', '<strong>Literal description</strong>',
                    md5('user-owner')::uuid);
            INSERT INTO evidence_collections (tenant_id, name, created_by, deleted_at)
            VALUES (md5('tenant-a')::uuid, 'Removed collection', md5('user-owner')::uuid, now());
            INSERT INTO evidence_investigations (tenant_id, collection_id, title, created_by)
            VALUES (md5('tenant-a')::uuid, md5('collection-a')::uuid, 'Synthetic configuration investigation',
                    md5('user-owner')::uuid);
            INSERT INTO evidence_evaluation_suites (tenant_id, collection_id, name, kind, status)
            VALUES (md5('tenant-a')::uuid, md5('collection-a')::uuid, 'Synthetic suite metadata', 'gold', 'draft');
            COMMIT;
        """)
        yield db, WorkspaceStore(schema), password
    finally:
        db.execute("remove E03 test schema", db.owner, schema, 'DROP SCHEMA IF EXISTS :"target_schema" CASCADE;')


def check_workspace_http(port, origin, db, store, password):
    default_headers = {"Origin": origin}
    base = f"http://127.0.0.1:{port}/api/v1"
    scope_a = f"/tenants/{TENANT_A}"
    scope_b = f"/tenants/{TENANT_B}"

    def expect(response, status, code=None):
        if (response.status_code != status or response.headers.get("cache-control") != "no-store"
                or (code and (response.headers.get("content-type") != "application/problem+json"
                              or response.json().get("code") != code))):
            raise ProbeError(f"E03 HTTP contract expected {status} {code or ''}, received {response.status_code}")
        return response

    def check(condition, label):
        if not condition:
            raise ProbeError(f"E03 HTTP assertion failed: {label}")

    def csrf(client):
        return expect(client.get("/auth/csrf?context=login"), 200).json()["csrf_token"]

    def credentials(actor):
        return {"email": f"{actor}@example.com", "password": password}

    def sign_in(client, actor, value, **kwargs):
        return client.post("/auth/login", json=credentials(actor), headers={"X-CSRF-Token": value, **kwargs})

    with (Client(base_url=base, headers=default_headers, trust_env=False, timeout=15) as owner,
          Client(base_url=base, headers=default_headers, trust_env=False, timeout=15) as second):
        expect(owner.get("/me"), 401, "session_required")
        expect(owner.get(scope_a + "/collections"), 401, "session_required")
        expect(owner.post("/auth/login", json=credentials("owner")), 403, "csrf_failed")
        expect(owner.get("/auth/csrf", headers={"Origin": "http://127.0.0.1:1024"}), 403, "origin_denied")
        first = csrf(owner)
        csrf(second)
        expect(sign_in(second, "owner", first), 403, "csrf_failed")
        expect(sign_in(owner, "owner", first, Origin="http://127.0.0.1:1024"), 403, "origin_denied")
        earlier_cookie = owner.cookies[PREAUTH]
        response = expect(sign_in(owner, "owner", first), 200)
        check("HttpOnly" in response.headers.get("set-cookie", "") and
              "SameSite=lax" in response.headers.get("set-cookie", ""), "session cookie flags")
        roles = {m["tenant_id"]: m["role"] for m in response.json()["memberships"]}
        check(roles == {TENANT_A: "owner", TENANT_B: "viewer"}, "two active memberships")
        expect(second.post("/auth/login", json=credentials("owner"),
                           headers={"X-CSRF-Token": first, "Cookie": f"{PREAUTH}={earlier_cookie}"}), 403, "csrf_failed")
        second.cookies.clear()
        wrong = csrf(second)
        expect(second.post("/auth/login", json={**credentials("owner"), "password": "incorrect password"},
                           headers={"X-CSRF-Token": wrong}), 401, "invalid_credentials")
        expect(sign_in(second, "owner", wrong), 403, "csrf_failed")
        stale = csrf(second)
        db.execute("expire E03 pre-auth challenge", db.owner, store.schema, """
            SET search_path TO :"target_schema", pg_temp;
            UPDATE preauth_csrf SET expires_at = now() - interval '1 second'
            WHERE consumed_at IS NULL;
        """)
        expect(sign_in(second, "owner", stale), 403, "csrf_failed")
        expect(sign_in(second, "disabled", csrf(second)), 401, "invalid_credentials")
        identity = expect(sign_in(second, "inactive", csrf(second)), 200).json()
        check(identity["memberships"] == [], "inactive membership is absent")

        provision_account(db, store.schema, "new-reader@example.com", "New synthetic workspace", password)
        identity = expect(sign_in(second, "new-reader", csrf(second)), 200).json()
        member, = identity["memberships"]
        check(member["role"] == "owner" and member["tenant_name"] == "New synthetic workspace",
              "provisioned workspace owner")
        expect(second.get(scope_a + "/collections"), 404, "not_found")

        first_session = owner.cookies[SESSION]
        old_csrf = expect(owner.get("/auth/csrf"), 200).json()["csrf_token"]
        expect(sign_in(owner, "owner", csrf(owner)), 200)
        check(owner.cookies[SESSION] != first_session, "login rotates cookie")
        expect(second.get("/me", headers={"Cookie": f"{SESSION}={first_session}"}), 401, "session_required")
        expect(owner.post("/auth/logout", headers={"X-CSRF-Token": old_csrf}), 403, "csrf_failed")
        expect(owner.post("/auth/logout"), 403, "csrf_failed")

        page = expect(owner.get(scope_a + "/collections", params={"limit": 1}), 200).json()
        cursor = page["next_cursor"]
        check(len(page["items"]) == 1 and bool(cursor), "keyset first page")
        following = expect(owner.get(scope_a + "/collections", params={"cursor": cursor}), 200).json()
        names = {record["data"]["name"] for record in page["items"] + following["items"]}
        check(names == {"Reference notes", "Synthetic collection a"} and following["next_cursor"] is None,
              "scoped page omits deleted collection")
        expect(owner.get(scope_b + "/collections", params={"cursor": cursor}), 422, "invalid_cursor")
        expect(owner.get(scope_a + "/collections", params={"cursor": cursor + "x"}), 422, "invalid_cursor")
        check(expect(owner.get(scope_b + "/investigations"), 200).json() == {"items": [], "next_cursor": None},
              "empty tenant list")
        suites = expect(owner.get(scope_a + "/evaluation-suites"), 200).json()["items"]
        check(len(suites) == 1 and set(suites[0]["data"]) == {"tenant_id", "name", "kind", "status"},
              "evaluation metadata only")

        current_cookie = owner.cookies[SESSION]
        authenticated_csrf = expect(owner.get("/auth/csrf"), 200).json()["csrf_token"]
        expect(owner.post("/auth/logout", headers={"X-CSRF-Token": authenticated_csrf}), 204)
        expect(owner.get("/me"), 401, "session_required")
        expect(second.get("/me", headers={"Cookie": f"{SESSION}={current_cookie}"}), 401, "session_required")

        for actor, role in (("viewer", "viewer"), ("editor", "editor")):
            identity = expect(sign_in(second, actor, csrf(second)), 200).json()
            check(identity["memberships"][0]["role"] == role, "role is drawn from membership")
            expect(second.get(scope_a + "/collections"), 200)
            expect(second.get(scope_b + "/collections"), 404, "not_found")
        db.execute("revoke E03 editor membership", db.owner, store.schema, """
            SET search_path TO :"target_schema", pg_temp;
            UPDATE memberships SET active = false
            WHERE user_id = md5('user-editor')::uuid AND tenant_id = md5('tenant-a')::uuid;
        """)
        expect(second.get(scope_a + "/collections"), 404, "not_found")
        check(expect(second.get("/me"), 200).json()["memberships"] == [], "revoked membership is absent")
        db.execute("expire E03 editor session", db.owner, store.schema, """
            SET search_path TO :"target_schema", pg_temp;
            UPDATE auth_sessions SET expires_at = now() - interval '1 second'
            WHERE user_id = md5('user-editor')::uuid;
        """)
        expect(second.get("/me"), 401, "session_required")
