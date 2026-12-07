"""Authenticated upload, source and ingestion progress routes."""

from contextlib import asynccontextmanager
import hmac
import json
import re
from threading import BoundedSemaphore
from time import monotonic
from uuid import UUID

from anyio import fail_after, sleep, to_thread
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from backend.app.upload_parser import MAX_BYTES, NON_TEXT_CHARACTERS, PARSER_REVISION, UploadRejected, upload_format
from backend.app.workspace import (
    RateLimit, WorkspaceError, csrf_context, digest, require_session, signed_value, token,
)
from scripts.project import ProbeError


router = APIRouter(prefix="/api/v1/tenants/{tenant_id}")
BODY_LIMIT = MAX_BYTES + 64 * 1024
MIME_TYPES = {"html": "text/html", "markdown": "text/markdown", "text": "text/plain"}
ERRORS = {
    "not_found": (404, "This workspace resource is unavailable."),
    "write_denied": (403, "An active owner or editor session is required."),
    "invalid_input": (422, "Check the file and upload fields."),
    "unsafe_filename": (422, "Use a plain filename without paths or reserved characters."),
    "unsupported_type": (415, "Choose an HTML, Markdown or plain text file."),
    "rights_required": (422, "Declare processing rights and enter a source notice."),
    "upload_size": (413, "Choose a nonempty file no larger than 10 MiB."),
    "idempotency_conflict": (409, "This request key was already used for different input."),
    "idempotency_expired": (409, "The replay window has expired. Check the document before submitting again."),
    "stale_parent": (409, "A newer version exists. Reload the document before uploading."),
    "duplicate_version": (409, "Choose a version label that has not been used for this document."),
    "uploads_disabled": (403, "The collection's source policy disables uploads."),
    "invalid_cursor": (422, "Reload the list or stream from its starting position."),
}

SCOPED_SOURCE = """
    JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (i.tenant_id, i.version_id)
    JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
    JOIN evidence_collections c ON (c.tenant_id, c.id) = (d.tenant_id, d.collection_id)
"""
VISIBLE_SOURCE = "v.status <> 'deleted' AND d.deleted_at IS NULL AND c.deleted_at IS NULL"


def reject(code):
    status, message = ERRORS[code]
    raise WorkspaceError(status, code, message)


def scoped_query(request, tenant, session, sql, **values):
    return request.app.state.workspace_store.query(rf"""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SELECT user_id FROM evidence_bind_tenant(:'session', :'tenant'::uuid) \gset
        {sql}
        COMMIT;
        """, tenant=tenant, session=digest(session), **values)


def editor_request(request, tenant, *, idempotent=True):
    origin = csrf_context(request, mutation=True)
    session, identity = require_session(request)
    member = next((m for m in identity["memberships"] if m["tenant_id"] == str(tenant)), None)
    if not member:
        reject("not_found")
    if member["role"] not in {"owner", "editor"}:
        reject("write_denied")
    csrf = token(request.headers.get("x-csrf-token"))
    if not csrf or not hmac.compare_digest(csrf, signed_value(session, "csrf:" + origin)):
        raise WorkspaceError(403, "csrf_failed", "Refresh the session and try again.")
    if not idempotent:
        return {"session": digest(session), "csrf": digest(csrf), "tenant": tenant}
    key = request.headers.get("idempotency-key", "")
    if not re.fullmatch(r"[!-~]{8,128}", key):
        raise WorkspaceError(422, "invalid_idempotency_key", "Supply an 8 to 128 character request key.")
    return {"session": digest(session), "csrf": digest(csrf), "tenant": tenant, "key": key}


class UploadForm(MultiPartParser):
    spool_max_size = BODY_LIMIT
    complete = False

    def on_end(self):
        self.complete = True

    async def parse(self):
        try:
            return await super().parse()
        except BaseException:
            # Starlette closes its own multipart failures. These also include
            # disconnects, malformed wire data and our streaming size limit.
            for file in self._files_to_close_on_error:
                file.close()
            raise


@asynccontextmanager
async def upload_form(request):
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "multipart/form-data":
        reject("invalid_input")

    async def bounded_body():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > BODY_LIMIT:
                reject("upload_size")
            yield chunk

    try:
        with fail_after(30):
            parser = UploadForm(request.headers, bounded_body(), max_files=1, max_fields=5,
                                max_part_size=16 * 1024)
            form = await parser.parse()
    except (MultiPartException, MultipartParseError, ClientDisconnect):
        reject("invalid_input")
    except TimeoutError:
        raise WorkspaceError(408, "upload_timeout", "The upload did not finish within 30 seconds.") from None
    try:
        if not parser.complete:
            reject("invalid_input")
        yield form
    finally:
        await form.close()


def upload_fields(form, document):
    fields = dict(form)
    required = {"file", "rights_confirmed", "source_notice", "title", "version_label"}
    if document:
        required.add("expected_parent_version_id")
    if required != fields.keys() or len(form.multi_items()) != len(fields):
        reject("invalid_input")
    file = fields.pop("file")
    if not isinstance(file, UploadFile) or not file.size:
        reject("invalid_input")
    if file.size > MAX_BYTES:
        reject("upload_size")
    try:
        kind = upload_format(file.filename)
    except UploadRejected as exc:
        reject(str(exc))
    if fields.pop("rights_confirmed") != "true":
        reject("rights_required")
    parent = fields.pop("expected_parent_version_id", "")
    try:
        parent = str(UUID(parent)) if document else ""
    except (AttributeError, ValueError):
        reject("invalid_input")
    for name, maximum in (("title", 240), ("version_label", 80), ("source_notice", 4000)):
        value = fields[name]
        if not isinstance(value, str):
            reject("invalid_input")
        value = value.strip()
        if not 1 <= len(value) <= maximum or NON_TEXT_CHARACTERS.search(value):
            reject("rights_required" if name == "source_notice" else "invalid_input")
        fields[name] = value
    return file, parent, {**fields, "rights_confirmed": True, "filename": file.filename,
                           "mime_type": MIME_TYPES[kind], "parser_revision": PARSER_REVISION}


async def upload(request, tenant, collection=None, document=None):
    auth = await to_thread.run_sync(editor_request, request, tenant)
    request.app.state.upload_limit.check()
    slots = request.app.state.upload_slots
    if not slots.acquire(blocking=False):
        raise WorkspaceError(429, "rate_limited", "Wait for the current uploads and try again.")
    try:
        async with upload_form(request) as form:
            file, parent, fields = upload_fields(form, document)
            data = await file.read(MAX_BYTES + 1)
        return await to_thread.run_sync(enqueue, request, auth, collection, document, parent, fields, data)
    finally:
        slots.release()


def enqueue(request, auth, collection, document, parent, fields, data):
    metadata = json.dumps(fields, ensure_ascii=False).encode("utf-8")
    result = request.app.state.workspace_store.query_with_bytes("""
        SELECT evidence_enqueue_upload(:'session', :'csrf', :'tenant'::uuid,
            nullif(:'collection', '')::uuid, nullif(:'document', '')::uuid, nullif(:'parent', '')::uuid,
            convert_from(decode($1, 'base64'), 'UTF8')::jsonb,
            decode($2, 'base64'), :'key')
        """, metadata, data, **auth, collection=collection or "", document=document or "", parent=parent)
    if "error" in result:
        reject(result["error"])
    return result


@router.post("/collections/{collection_id}/documents", status_code=202, operation_id="uploadDocument")
async def upload_document(request: Request, tenant_id: UUID, collection_id: UUID):
    return await upload(request, tenant_id, collection=collection_id)


@router.post("/documents/{document_id}/versions", status_code=202, operation_id="uploadDocumentVersion")
async def upload_version(request: Request, tenant_id: UUID, document_id: UUID):
    return await upload(request, tenant_id, document=document_id)


def record(identifier, tenant, kind, data):
    return {"id": identifier, "tenant_id": tenant, "kind": kind, "data": data}


@router.get("/collections/{collection_id}/documents", operation_id="listDocuments")
def documents(request: Request, tenant_id: UUID, collection_id: UUID,
              cursor: str = Query("", max_length=512), limit: int = Query(25, ge=1, le=100)):
    session, _ = require_session(request)
    scope = f"documents:{tenant_id}:{collection_id}:"
    after = ""
    if cursor:
        after, _, signature = cursor.partition(".")
        if not re.fullmatch(r"[a-f0-9-]{36}", after) or not hmac.compare_digest(
            token(signature), signed_value(session, scope + after)
        ):
            reject("invalid_cursor")
    page = scoped_query(request, tenant_id, session, """
        SELECT coalesce((SELECT jsonb_build_object('collection_name', c.name, 'rows',
          (SELECT coalesce(jsonb_agg(to_jsonb(page) ORDER BY id), '[]'::jsonb)
           FROM (SELECT id, title, source_kind FROM evidence_documents
                 WHERE tenant_id = :'tenant'::uuid AND collection_id = c.id AND deleted_at IS NULL
                   AND (nullif(:'after', '') IS NULL OR id > nullif(:'after', '')::uuid)
                 ORDER BY id LIMIT :count) page))
          FROM evidence_collections c WHERE (c.tenant_id, c.id) = (:'tenant'::uuid, :'collection'::uuid)
            AND c.deleted_at IS NULL), 'null'::jsonb);
    """, collection=collection_id, after=after, count=limit + 1)
    if page is None:
        reject("not_found")
    rows = page["rows"]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]["id"]
        next_cursor = last + "." + signed_value(session, scope + last)
    return {"items": [record(row.pop("id"), tenant_id, "document", row) for row in rows[:limit]],
            "next_cursor": next_cursor, "collection_name": page["collection_name"]}


@router.get("/documents/{document_id}", operation_id="getDocumentAndVersions")
def document(request: Request, tenant_id: UUID, document_id: UUID):
    session, _ = require_session(request)
    row = scoped_query(request, tenant_id, session, """
      SELECT coalesce((SELECT jsonb_build_object('title', d.title, 'collection_id', d.collection_id,
        'source_kind', d.source_kind, 'versions', (SELECT coalesce(jsonb_agg(
          jsonb_build_object('id', v.id, 'label', v.version_label, 'sequence_no', v.sequence_no,
            'status', v.status, 'job_id', i.job_id, 'phase', j.progress_detail->>'phase',
            'validation', v.validation) ORDER BY v.sequence_no DESC),
          '[]'::jsonb)
          FROM evidence_document_versions v
          LEFT JOIN evidence_ingestions i ON (i.tenant_id, i.version_id) = (v.tenant_id, v.id)
          LEFT JOIN job_runs j ON (j.tenant_id, j.id) = (i.tenant_id, i.job_id)
          WHERE (v.tenant_id, v.document_id) = (d.tenant_id, d.id) AND v.status <> 'deleted'))
        FROM evidence_documents d JOIN evidence_collections c
          ON (c.tenant_id, c.id) = (d.tenant_id, d.collection_id)
        WHERE (d.tenant_id, d.id) = (:'tenant'::uuid, :'document'::uuid)
          AND d.deleted_at IS NULL AND c.deleted_at IS NULL), 'null'::jsonb);
    """, document=document_id)
    if row is None:
        reject("not_found")
    return record(document_id, tenant_id, "document", row)


@router.get("/versions/{version_id}/source", operation_id="getVersionSource")
def source(request: Request, tenant_id: UUID, version_id: UUID):
    session, _ = require_session(request)
    row = scoped_query(request, tenant_id, session, f"""
      SELECT coalesce((SELECT jsonb_build_object('document_id', d.id, 'label', v.version_label,
        'filename', i.filename, 'notice', v.source_notice, 'source_sha256', v.source_sha256,
        'parser_revision', v.parser_revision, 'validation', v.validation, 'sections',
        (SELECT coalesce(jsonb_agg(to_jsonb(s) - 'tenant_id' - 'document_version_id' ORDER BY s.ordinal),
                        '[]'::jsonb) FROM evidence_sections s
          WHERE (s.tenant_id, s.document_version_id) = (v.tenant_id, v.id)))
        FROM evidence_document_versions v
        JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
        JOIN evidence_collections c ON (c.tenant_id, c.id) = (d.tenant_id, d.collection_id)
        LEFT JOIN evidence_ingestions i ON (i.tenant_id, i.version_id) = (v.tenant_id, v.id)
        WHERE (v.tenant_id, v.id) = (:'tenant'::uuid, :'version'::uuid) AND v.status = 'ready'
          AND {VISIBLE_SOURCE}), 'null'::jsonb);
    """, version=version_id)
    if row is None:
        reject("not_found")
    return record(version_id, tenant_id, "source_version", row)


@router.get("/jobs/{job_id}", operation_id="getSharedJob")
def job(request: Request, tenant_id: UUID, job_id: UUID):
    session, _ = require_session(request)
    row = scoped_query(request, tenant_id, session, f"""
      SELECT coalesce((SELECT evidence_ingestion_job(j) FROM job_runs j
        JOIN evidence_ingestions i ON (i.tenant_id, i.job_id) = (j.tenant_id, j.id)
        {SCOPED_SOURCE} WHERE (j.tenant_id, j.id) = (:'tenant'::uuid, :'job'::uuid)
          AND {VISIBLE_SOURCE}), evidence_index_job(:'tenant'::uuid, :'job'::uuid),
          evidence_saved_research_job(:'session', :'tenant'::uuid, :'job'::uuid), 'null'::jsonb);
    """, job=job_id)
    if row is None:
        reject("not_found")
    return row


@router.post("/jobs/{job_id}/cancel", operation_id="cancelJob")
def cancel(request: Request, tenant_id: UUID, job_id: UUID):
    auth = editor_request(request, tenant_id)
    result = request.app.state.workspace_store.query(
        "SELECT evidence_cancel_ingestion(:'session', :'csrf', :'tenant'::uuid, :'job'::uuid, :'key');",
        **auth, job=job_id,
    )
    if "error" in result:
        reject(result["error"])
    return record(job_id, tenant_id, "job", result)


def event_batch(request, tenant, session, cursor):
    return scoped_query(request, tenant, session, f"""
      WITH retained AS MATERIALIZED (
        SELECT e.id, e.topic, e.payload
        FROM tenant_events e
        JOIN evidence_ingestions i ON i.tenant_id = e.tenant_id AND i.job_id::text = e.payload->>'job_id'
        {SCOPED_SOURCE}
        WHERE e.tenant_id = :'tenant'::uuid AND e.topic = 'job.progress'
          AND {VISIBLE_SOURCE} AND e.created_at > statement_timestamp() - interval '7 days'
        ORDER BY e.id DESC LIMIT 500
      ), boundary AS (
        SELECT coalesce(max(id), 0) AS head, count(*) AS retained_count FROM retained
      )
      SELECT jsonb_build_object('head', head, 'resync',
          :'cursor' <> '' AND nullif(:'cursor', '')::bigint <> head AND NOT EXISTS (
            SELECT FROM retained WHERE id = nullif(:'cursor', '')::bigint
          ) AND (:'cursor' <> '0' OR retained_count = 500),
        'events', (SELECT coalesce(jsonb_agg(to_jsonb(page) ORDER BY id), '[]'::jsonb)
          FROM (SELECT * FROM retained WHERE id > coalesce(nullif(:'cursor', '')::bigint, head)
            ORDER BY id LIMIT 50) page)) FROM boundary;
    """, cursor=cursor)


@router.get("/events", operation_id="streamTenantEvents")
async def events(request: Request, tenant_id: UUID):
    csrf_context(request)
    session, _ = await to_thread.run_sync(require_session, request)
    cursor = request.headers.get("last-event-id", "")
    if cursor and (not re.fullmatch(r"[0-9]{1,19}", cursor) or int(cursor) > 2**63 - 1):
        reject("invalid_cursor")
    if cursor:
        cursor = str(int(cursor))
    # Zero is an empty snapshot marker, never an event ID. A reconnect with
    # that marker needs a fresh snapshot because intervening events may age out.
    if cursor == "0":
        cursor = ""
    slots = request.app.state.event_slots
    if not slots.acquire(blocking=False):
        raise WorkspaceError(429, "rate_limited", "Live updates are busy. Retry in a moment.")
    try:
        batch = await to_thread.run_sync(event_batch, request, tenant_id, session, cursor)
    except BaseException:
        slots.release()
        raise

    async def stream():
        nonlocal cursor, batch
        heartbeat = monotonic()
        try:
            yield "retry: 1500\n: connected\n\n"
            while True:
                if not cursor or batch["resync"]:
                    cursor = str(batch["head"])
                    yield f"id: {cursor}\nevent: resync_required\ndata: {{}}\n\n"
                else:
                    for event in batch["events"]:
                        cursor = str(event["id"])
                        payload = json.dumps(event["payload"], separators=(",", ":"))
                        yield f"id: {cursor}\nevent: job.progress\ndata: {payload}\n\n"
                if monotonic() - heartbeat >= 10:
                    yield ": heartbeat\n\n"
                    heartbeat = monotonic()
                if len(batch["events"]) < 50:
                    await sleep(1)
                batch = await to_thread.run_sync(event_batch, request, tenant_id, session, cursor)
        except (WorkspaceError, ProbeError):
            # End the response and let the browser reauthorize on reconnect.
            return
        finally:
            slots.release()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


def install_ingestion(app):
    app.state.upload_limit = RateLimit(30)
    app.state.upload_slots = BoundedSemaphore(2)
    app.state.event_slots = BoundedSemaphore(12)
    app.include_router(router)
