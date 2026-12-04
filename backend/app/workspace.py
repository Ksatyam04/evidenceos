"""Session and read-only workspace routes on the local PostgreSQL runtime role."""

from base64 import b64decode, b64encode
from collections import deque
from hashlib import sha256
import hmac
import json
import os
import re
from secrets import token_bytes, token_urlsafe
import shutil
from threading import BoundedSemaphore, Lock
from time import monotonic
from uuid import UUID

from argon2.low_level import Type, hash_secret
from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from scripts.project import ProbeError, database_connection, database_settings, run_probe


ORIGIN = "http://127.0.0.1:5104"
SESSION = "evidenceos_session"
PREAUTH = "evidenceos_preauth"
AUTH_PATH = "/api/v1/auth"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class WorkspaceError(Exception):
    def __init__(self, status, code, detail):
        self.status = status
        self.code = code
        self.detail = detail


class WorkspaceStore:
    def __init__(self, schema="public"):
        self.schema = schema

    def query(self, sql, **values):
        psql = shutil.which("psql.exe")
        if not psql:
            raise ProbeError("configured psql unavailable")
        connection = database_connection(database_settings().get("DATABASE_URL", ""))
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
        env.update(connection, PGCLIENTENCODING="UTF8",
                   PGOPTIONS="-c lock_timeout=3000 -c statement_timeout=5000")
        variables = {"schema": self.schema, **values}
        for name, value in variables.items():
            env[f"EVIDENCEOS_SQL_{name}"] = str(value)
        # psql quotes these values as SQL literals/identifiers, and none appear
        # in the subprocess command line. SQL fragments below are static.
        bindings = "\n".join(f"\\getenv {name} EVIDENCEOS_SQL_{name}" for name in variables)
        command = [psql, "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=terse"]
        result = run_probe(command, env=env, timeout=8, input_text=(
            f'{bindings}\nSET search_path TO :"schema", pg_temp;\n{sql}\n'
        ))
        if result.returncode:
            if "ERROR:  active tenant membership required" in result.stderr:
                raise WorkspaceError(404, "not_found", "This workspace is unavailable.")
            raise ProbeError("workspace database operation failed")
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise ProbeError("unexpected workspace database response") from None

    def query_with_bytes(self, sql, *payloads, **values):
        # Only generated base64 enters psql meta-commands. Use protocol
        # parameters for private content so the SQL statement carries no data.
        encoded = "\n".join(f"\\set bytes{index} '{b64encode(data).decode('ascii')}'"
                            for index, data in enumerate(payloads))
        bindings = " ".join(f":bytes{index}" for index in range(len(payloads)))
        return self.query(f"{encoded}\n{sql}\n\\bind {bindings}\n\\g", **values)


class RateLimit:
    def __init__(self, limit):
        self.limit = limit
        self.attempts = deque()
        self.lock = Lock()

    def check(self):
        with self.lock:
            now = monotonic()
            while self.attempts and now - self.attempts[0] >= 60:
                self.attempts.popleft()
            if len(self.attempts) >= self.limit:
                raise WorkspaceError(429, "rate_limited", "Wait a minute and try again.")
            self.attempts.append(now)


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def proof(password, salt=None):
    if salt:
        salt = b64decode(salt + "==", validate=True)
    else:
        salt = token_bytes(16)
    return hash_secret(password.encode("utf-8"), salt, time_cost=3,
                       memory_cost=65536, parallelism=4, hash_len=32, type=Type.ID).decode("ascii")


def signed_value(session, purpose):
    value = hmac.digest(session.encode("ascii"), purpose.encode("ascii"), "sha256")
    return b64encode(value, altchars=b"-_").decode("ascii").rstrip("=")


def token(value):
    return value if value and TOKEN.fullmatch(value) else ""


def csrf_context(request, *, mutation=False):
    expected = request.app.state.workspace_origin
    origin = request.headers.get("origin")
    if ((mutation or origin is not None) and origin != expected) or (
        request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")
    ):
        raise WorkspaceError(403, "origin_denied", "Use the local EvidenceOS interface.")
    return expected


def preauth_hash(cookie, csrf, origin):
    return digest(f"{cookie}:{csrf}:{origin}")


def session_data(store, session):
    if not session:
        return None
    return store.query("SELECT coalesce(evidence_session(:'session'), 'null'::jsonb);",
                       session=digest(session))


def require_session(request):
    session = token(request.cookies.get(SESSION))
    identity = session_data(request.app.state.workspace_store, session)
    if identity is None:
        raise WorkspaceError(401, "session_required", "Sign in to continue.")
    return session, identity


def set_cookie(response, name, value, lifetime, path):
    response.set_cookie(name, value, max_age=lifetime, path=path, httponly=True, samesite="lax")


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=128)


router = APIRouter(prefix="/api/v1")


@router.get("/auth/csrf", operation_id="getCsrf")
def issue_csrf(request: Request, response: Response, context: str = ""):
    origin = csrf_context(request)
    store = request.app.state.workspace_store
    session = token(request.cookies.get(SESSION))
    identity = session_data(store, session) if context != "login" else None
    if identity is not None:
        return {"csrf_token": signed_value(session, "csrf:" + origin), "expires_at": identity["expires_at"]}

    request.app.state.csrf_limit.check()
    cookie = token_urlsafe(32)
    csrf = token_urlsafe(32)
    expires = store.query("SELECT to_jsonb(evidence_issue_preauth(:'preauth'));",
                          preauth=preauth_hash(cookie, csrf, origin))
    set_cookie(response, PREAUTH, cookie, 600, AUTH_PATH)
    return {"csrf_token": csrf, "expires_at": expires}


@router.post("/auth/login", operation_id="login")
def login(credentials: Credentials, request: Request, response: Response):
    origin = csrf_context(request, mutation=True)
    cookie = token(request.cookies.get(PREAUTH))
    csrf = token(request.headers.get("X-CSRF-Token"))
    if not cookie or not csrf:
        raise WorkspaceError(403, "csrf_failed", "Refresh the sign-in form and try again.")

    email = credentials.email.strip()
    if not EMAIL.fullmatch(email) or "\x00" in email:
        raise WorkspaceError(422, "invalid_input", "Enter a valid email address.")

    request.app.state.login_limit.check()
    preauth = preauth_hash(cookie, csrf, origin)
    store = request.app.state.workspace_store
    slots = request.app.state.login_slots
    if not slots.acquire(blocking=False):
        raise WorkspaceError(429, "rate_limited", "Wait a moment and try again.")
    try:
        salt = store.query("SELECT coalesce(to_jsonb(evidence_login_salt(:'email', :'preauth')), 'null'::jsonb);",
                           email=email, preauth=preauth)
        verifier = proof(credentials.password, salt)
    finally:
        slots.release()
    session = token_urlsafe(32)
    previous = token(request.cookies.get(SESSION))
    status = store.query(
        "SELECT evidence_create_session(:'email', :'proof', :'preauth', :'previous', :'session', :'csrf');",
        email=email, proof=verifier, preauth=preauth, previous=digest(previous),
        session=digest(session), csrf=digest(signed_value(session, "csrf:" + origin)),
    )
    if status == 403:
        raise WorkspaceError(403, "csrf_failed", "Refresh the sign-in form and try again.")
    if status == 401:
        raise WorkspaceError(401, "invalid_credentials", "The email or password is incorrect.")
    identity = session_data(store, session)
    if identity is None:
        raise WorkspaceError(401, "session_required", "Sign in to continue.")
    response.delete_cookie(PREAUTH, path=AUTH_PATH, httponly=True, samesite="lax")
    set_cookie(response, SESSION, session, 8 * 60 * 60, "/")
    return {key: identity[key] for key in ("user", "memberships")}


@router.post("/auth/logout", status_code=204, operation_id="logout")
def logout(request: Request, response: Response):
    origin = csrf_context(request, mutation=True)
    session, _ = require_session(request)
    csrf = token(request.headers.get("X-CSRF-Token"))
    if not csrf or not hmac.compare_digest(csrf, signed_value(session, "csrf:" + origin)):
        raise WorkspaceError(403, "csrf_failed", "Refresh the session and try again.")
    revoked = request.app.state.workspace_store.query(
        "SELECT to_jsonb(evidence_revoke_session(:'session', :'csrf'));", session=digest(session), csrf=digest(csrf),
    )
    if not revoked:
        raise WorkspaceError(401, "session_required", "Sign in to continue.")
    response.delete_cookie(SESSION, httponly=True, samesite="lax")
    response.delete_cookie(PREAUTH, path=AUTH_PATH, httponly=True, samesite="lax")


@router.get("/me", operation_id="getMe")
def me(request: Request):
    _, identity = require_session(request)
    return {key: identity[key] for key in ("user", "memberships")}


PAGE_SOURCES = {
    "collection": ("jsonb_build_object('name', r.name, 'description', r.description)",
                   "evidence_collections r", "r.deleted_at IS NULL"),
    "investigation": ("jsonb_build_object('title', r.title)", "evidence_investigations r",
                      "r.archived_at IS NULL"),
    "evaluation_suite": ("jsonb_build_object('name', r.name, 'kind', r.kind, 'status', r.status)",
                         "evidence_evaluation_suites r", "true"),
}


def resource_page(request, tenant_id, kind, cursor, limit):
    session, _ = require_session(request)
    start = ""
    scope = f"page:{tenant_id}:{kind}:"
    if cursor:
        start, separator, signature = cursor.partition(".")
        if not separator or not re.fullmatch(r"[a-f0-9-]{36}", start) or not hmac.compare_digest(
            token(signature), signed_value(session, scope + start)
        ):
            raise WorkspaceError(422, "invalid_cursor", "Reload the list from its first page.")

    data, relation, visible = PAGE_SOURCES[kind]
    if kind != "collection":
        relation += (" JOIN evidence_collections c ON c.tenant_id = r.tenant_id"
                     " AND c.id = r.collection_id AND c.deleted_at IS NULL")
    # Only the final SELECT produces rows on stdout. Binding is transaction-local.
    rows = request.app.state.workspace_store.query(f"""
        BEGIN READ ONLY;
        SELECT user_id FROM evidence_bind_tenant(:'session', :'tenant'::uuid) \\gset
        SELECT coalesce(jsonb_agg(record ORDER BY id), '[]'::jsonb)
        FROM (
            SELECT r.id, jsonb_build_object('id', r.id, 'kind', :'kind',
                'data', {data} || jsonb_build_object('tenant_id', r.tenant_id)) AS record
            FROM {relation} WHERE r.tenant_id = :'tenant'::uuid AND {visible}
              AND (nullif(:'start', '') IS NULL OR r.id > nullif(:'start', '')::uuid)
            ORDER BY r.id LIMIT :count
        ) page;
        COMMIT;
        """, session=digest(session), tenant=tenant_id, start=start, count=limit + 1, kind=kind)
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]["id"]
        next_cursor = last + "." + signed_value(session, scope + last)
    return {"items": rows[:limit], "next_cursor": next_cursor}


@router.get("/tenants/{tenant_id}/collections", operation_id="listCollections")
def collections(request: Request, tenant_id: UUID, cursor: str = Query("", max_length=512),
                limit: int = Query(25, ge=1, le=100)):
    return resource_page(request, tenant_id, "collection", cursor, limit)


@router.get("/tenants/{tenant_id}/investigations", operation_id="listInvestigations")
def investigations(request: Request, tenant_id: UUID, cursor: str = Query("", max_length=512),
                   limit: int = Query(25, ge=1, le=100)):
    return resource_page(request, tenant_id, "investigation", cursor, limit)


@router.get("/tenants/{tenant_id}/evaluation-suites", operation_id="listEvaluationRegistry")
def evaluation_suites(request: Request, tenant_id: UUID, cursor: str = Query("", max_length=512),
                      limit: int = Query(25, ge=1, le=100)):
    return resource_page(request, tenant_id, "evaluation_suite", cursor, limit)


def install_workspace(app, store=None, origin=ORIGIN):
    app.state.workspace_store = store if store is not None else WorkspaceStore()
    app.state.workspace_origin = origin
    app.state.csrf_limit = RateLimit(60)
    app.state.login_limit = RateLimit(20)
    app.state.login_slots = BoundedSemaphore(2)
    app.include_router(router)
