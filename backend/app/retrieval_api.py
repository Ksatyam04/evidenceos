"""Collection index lifecycle and unsaved, explicitly scoped retrieval."""

from base64 import b64decode
import hmac
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.ingestion_api import editor_request, record, reject, scoped_query
from backend.app.retrieval import CONFIG, DIMENSION, MODEL_SHA, REVISION, RUNTIME, TOKENIZER_SHA
from backend.app.retrieval import MiniLM, ModelUnavailable, rank
from backend.app.upload_parser import CHUNKER_REVISION, NON_TEXT_CHARACTERS
from backend.app.workspace import WorkspaceError, digest, require_session, signed_value, token


router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/collections/{collection_id}")
ERRORS = {
    "owner_required": (403, "An active workspace owner must promote an index."),
    "invalid_index_input": (422, "Use the collection's supported embedding model and chunker revision."),
    "index_size": (422, "Choose versions with at most 2,000 chunks in total."),
    "index_not_ready": (409, "Only a ready hybrid index can be promoted."),
    "index_incomplete": (409, "The index artifact or its source scope is incomplete."),
}


def unique_ids(value):
    if len(set(value)) != len(value):
        raise ValueError("duplicate versions")
    return value


def valid_question(value: str) -> str:
    if NON_TEXT_CHARACTERS.search(value) or not value.strip():
        raise ValueError("invalid question")
    return value


class IndexInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_version_ids: list[UUID] = Field(min_length=1, max_length=500)
    embedding_model_id: UUID
    chunker_revision: str = Field(min_length=1, max_length=120)
    _unique = field_validator("document_version_ids")(unique_ids)


class Promotion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index_revision_id: UUID


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    document_version_ids: list[UUID] = Field(min_length=1, max_length=40)
    method: Literal["bm25", "dense", "rrf"]
    index_revision_id: UUID | None = None
    limit: int = Field(default=5, ge=1, le=20)
    _unique = field_validator("document_version_ids")(unique_ids)
    _question = field_validator("question")(valid_question)


def uuid_array(values):
    return "{" + ",".join(str(value) for value in values) + "}"


@router.get("/indexes", operation_id="listIndexRevisions")
def indexes(request: Request, tenant_id: UUID, collection_id: UUID,
            cursor: str = Query("", max_length=512), limit: int = Query(25, ge=1, le=100),
            revision_id: UUID | None = None):
    session, _ = require_session(request)
    scope = f"indexes:{tenant_id}:{collection_id}:"
    after = ""
    if cursor:
        after, _, signature = cursor.partition(".")
        try:
            UUID(after)
        except ValueError:
            reject("invalid_cursor")
        if not hmac.compare_digest(token(signature), signed_value(session, scope + after)):
            reject("invalid_cursor")
    page = scoped_query(request, tenant_id, session, """
      SELECT coalesce((SELECT jsonb_build_object('embedding_model_id', evidence_minilm_id(c.tenant_id),
        'rows', (SELECT coalesce(jsonb_agg(to_jsonb(p) ORDER BY id), '[]'::jsonb) FROM (
          SELECT id, state, manifest_sha256, created_at, coalesce((
            SELECT jsonb_agg(m.document_version_id ORDER BY m.document_version_id) FROM evidence_index_members m
            JOIN evidence_document_versions v ON (v.tenant_id, v.id) = (m.tenant_id, m.document_version_id)
            JOIN evidence_documents d ON (d.tenant_id, d.id) = (v.tenant_id, v.document_id)
            WHERE (m.tenant_id, m.index_revision_id) = (r.tenant_id, r.id)
              AND d.collection_id = r.collection_id AND v.status = 'ready' AND d.deleted_at IS NULL
          ), '[]'::jsonb) AS document_version_ids FROM evidence_index_revisions r
          WHERE (r.tenant_id, r.collection_id) = (c.tenant_id, c.id)
            AND r.configuration->>'format' = :'format' AND r.state IN ('ready', 'active', 'superseded')
            AND (nullif(:'revision', '') IS NULL OR r.id = nullif(:'revision', '')::uuid)
            AND (nullif(:'after', '') IS NULL OR id > nullif(:'after', '')::uuid)
          ORDER BY id LIMIT :count
        ) p))
        FROM evidence_collections c WHERE (c.tenant_id, c.id) = (:'tenant'::uuid, :'collection'::uuid)
          AND c.deleted_at IS NULL), 'null'::jsonb);
    """, collection=collection_id, after=after, count=limit + 1, format=CONFIG["format"],
        revision=revision_id or "")
    if page is None:
        reject("not_found")
    rows = page.pop("rows")
    cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]["id"]
        cursor = last + "." + signed_value(session, scope + last)
    return {**page, "chunker_revision": CHUNKER_REVISION, "next_cursor": cursor,
            "items": [record(row.pop("id"), tenant_id, "index", row) for row in rows[:limit]]}


def mutate(request, tenant, collection, versions=(), model=None, chunker="", revision=None):
    auth = editor_request(request, tenant)
    result = request.app.state.workspace_store.query("""
      SELECT evidence_index_mutate(:'session', :'csrf', :'tenant'::uuid, :'collection'::uuid,
        :'versions'::uuid[], nullif(:'model','')::uuid, :'chunker', nullif(:'revision','')::uuid, :'key');
    """, **auth, collection=collection, versions=uuid_array(versions), model=model or "",
        chunker=chunker, revision=revision or "")
    if code := result.get("error"):
        if code in ERRORS:
            status, detail = ERRORS[code]
            raise WorkspaceError(status, code, detail)
        reject(code)
    return result


@router.post("/indexes", status_code=202, operation_id="rebuildIndex")
def rebuild(request: Request, tenant_id: UUID, collection_id: UUID, data: IndexInput):
    return mutate(request, tenant_id, collection_id, data.document_version_ids,
                  data.embedding_model_id, data.chunker_revision)


@router.put("/active-index", operation_id="promoteIndex")
def promote(request: Request, tenant_id: UUID, collection_id: UUID, data: Promotion):
    return mutate(request, tenant_id, collection_id, revision=data.index_revision_id)


def read_index(store, session, tenant, collection, versions, revision, *, candidates, vectors=False):
    row = store.query("""
      BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
      SELECT coalesce(evidence_read_index(:'session', :'tenant'::uuid, :'collection'::uuid,
        nullif(:'revision', '')::uuid, :'versions'::uuid[], :'candidates'::boolean, :'vectors'::boolean),
        'null'::jsonb);
      COMMIT;
    """, session=digest(session), tenant=tenant, collection=collection, versions=uuid_array(versions),
        revision=revision or "", candidates=candidates, vectors=vectors)
    if row is None:
        reject("not_found")
    return row


def dense_scores(model, rows, question):
    vector, = model.encode([question])
    np = model.np
    matrix = np.frombuffer(b"".join(b64decode(row["embedding"]) for row in rows), dtype="<f4")
    matrix = matrix.reshape(len(rows), DIMENSION).astype(np.float64)
    norms = np.linalg.norm(matrix, axis=1)
    if not np.isfinite(matrix).all() or not np.allclose(norms, 1.0, rtol=0, atol=2e-5):
        raise WorkspaceError(409, "index_incomplete", ERRORS["index_incomplete"][1])
    query = vector.astype(np.float64)
    scores = np.clip((matrix @ query) / (norms * np.linalg.norm(query)), -1.0, 1.0)
    return {row["chunk_id"]: float(score) for row, score in zip(rows, scores, strict=True)}


@router.post("/search", operation_id="searchIndex")
def search(request: Request, tenant_id: UUID, collection_id: UUID, data: SearchInput):
    session, _ = require_session(request)
    store = request.app.state.workspace_store
    slots = request.app.state.retrieval_slots
    if not slots.acquire(blocking=False):
        raise WorkspaceError(429, "rate_limited", "Wait for the current retrieval request and try again.")
    try:
        return retrieve(store, request.app.state.embedder, session, tenant_id, collection_id, data)
    finally:
        slots.release()


def retrieve(store, embedder, session, tenant, collection, data):
    dense = data.method != "bm25"
    scope = (store, session, tenant, collection, data.document_version_ids)
    snapshot = read_index(*scope, data.index_revision_id, candidates=True, vectors=dense)
    rows = snapshot.pop("candidates")
    config = snapshot["configuration"]
    model = snapshot["model"]
    if (any(config.get(key) != value for key, value in CONFIG.items())
            or (model["revision"], model["file_sha256"], model["tokenizer_revision"], model["runtime_revision"])
            != (REVISION, MODEL_SHA, TOKENIZER_SHA, RUNTIME)):
        raise WorkspaceError(409, "index_revision_unavailable", "The pinned index runtime is unavailable.")
    try:
        scores = dense_scores(embedder, rows, data.question) if dense else None
    except ModelUnavailable:
        raise WorkspaceError(503, "model_unavailable", "The pinned local embedding model is unavailable.") from None
    by_id = {row["chunk_id"]: row for row in rows}
    hits = []
    for chunk_id, score in rank(rows, data.question, data.method, data.limit, scores):
        row = by_id[chunk_id]
        hits.append({"chunk_id": chunk_id, "section_id": row["section_id"],
                     "document_version_id": row["version_id"], "source_sha256": row["source_sha256"],
                     "anchor": row["anchor"], "passage": row["passage"], "score": score})
    latest = read_index(*scope, snapshot["index_revision_id"], candidates=False)
    if latest["manifest_sha256"] != snapshot["manifest_sha256"]:
        reject("not_found")
    return {"method": data.method, "hits": hits, "provenance": {
        **snapshot, "tenant_id": tenant, "collection_id": collection, "limit": data.limit,
        "prompt_revision": None,
    }}


def install_retrieval(app):
    app.state.embedder = MiniLM()
    app.state.retrieval_slots = BoundedSemaphore(1)
    app.include_router(router)
