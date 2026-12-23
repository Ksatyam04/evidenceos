"""Saved, tenant-scoped retrieval and deterministic source comparisons."""

import json
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.ingestion_api import editor_request, record, reject
from backend.app.notes import keyring
from backend.app.retrieval_api import SearchInput, search, unique_ids, uuid_array, valid_question
from backend.app.upload_parser import NON_TEXT_CHARACTERS
from backend.app.workspace import WorkspaceError, digest, require_session


router = APIRouter(prefix="/api/v1/tenants/{tenant_id}")
ERRORS = {
    "index_scope_unavailable": (409, "Build or select an index that covers all selected versions."),
    "investigation_archived": (409, "This investigation is archived."),
    "different_documents": (422, "Compare two versions of the same document."),
    "model_unavailable": (503, "Generated results are unavailable. Select retrieval mode to continue."),
}


def plain_text(value):
    if NON_TEXT_CHARACTERS.search(value):
        raise ValueError("invalid text")
    return value


class CreateInvestigation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    collection_id: UUID
    title: str = Field(min_length=1, max_length=240)
    _title = field_validator("title")(plain_text)


class QueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    document_version_ids: list[UUID] = Field(min_length=1, max_length=40)
    index_revision_id: UUID | None = None
    retriever: Literal["bm25", "dense", "rrf"] = "rrf"
    mode: Literal["retrieval", "generation"]
    tools_enabled: bool = False
    _unique = field_validator("document_version_ids")(unique_ids)
    _question = field_validator("question")(valid_question)


class UpdateInvestigation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str | None = Field(default=None, min_length=1, max_length=240)
    archived: bool | None = None

    @model_validator(mode="after")
    def changed_fields(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("supply a title or archive state")
        if self.title is not None:
            plain_text(self.title)
        return self


class ComparisonInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_version_id: UUID
    to_version_id: UUID
    mode: Literal["retrieval", "generation"]

    @model_validator(mode="after")
    def distinct_versions(self):
        if self.from_version_id == self.to_version_id:
            raise ValueError("choose two versions")
        return self


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: Literal["supported", "unsupported", "wrong_version", "missing_evidence", "unsafe"]
    comment: str = Field(default="", max_length=4000)
    _comment = field_validator("comment")(plain_text)


def mutate(request, auth, action, target, data, ranked=None):
    payload = json.dumps(data).encode("utf-8")
    result = request.app.state.workspace_store.query_with_bytes("""
      SELECT evidence_investigation_write(:'session', :'csrf', :'tenant'::uuid, :'action',
        :'target'::uuid, :'key', convert_from(decode($1, 'base64'), 'UTF8')::jsonb,
        nullif(convert_from(decode($2, 'base64'), 'UTF8')::jsonb, 'null'::jsonb))
    """, payload, json.dumps(ranked).encode("utf-8"), **auth, action=action, target=target)
    if code := result.get("error"):
        if code in ERRORS:
            status, message = ERRORS[code]
            raise WorkspaceError(status, code, message)
        reject(code)
    return result


def read(request, tenant, resource, kind):
    session, _ = require_session(request)
    result = request.app.state.workspace_store.query("""
      BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
      SELECT coalesce(evidence_investigation_read(:'session', :'tenant'::uuid,
        :'resource'::uuid, :'kind'), 'null'::jsonb);
      COMMIT;
    """, session=digest(session), tenant=tenant, resource=resource, kind=kind)
    if result is None:
        reject("not_found")
    return result


@router.post("/investigations", status_code=201, operation_id="createInvestigation")
def create(request: Request, tenant_id: UUID, data: CreateInvestigation):
    return mutate(request, editor_request(request, tenant_id), "create_investigation",
                  data.collection_id, {"title": data.title})


@router.get("/investigations/{investigation_id}", operation_id="getInvestigation")
def investigation(request: Request, response: Response, tenant_id: UUID, investigation_id: UUID):
    row = read(request, tenant_id, investigation_id, "investigation")
    response.headers["ETag"] = f'"{row["revision"]}"'
    return record(investigation_id, tenant_id, "investigation", row)


@router.patch("/investigations/{investigation_id}", operation_id="updateInvestigation")
def update(request: Request, response: Response, tenant_id: UUID, investigation_id: UUID, data: UpdateInvestigation):
    auth = editor_request(request, tenant_id, idempotent=False)
    version = re.fullmatch(r'"([1-9][0-9]{0,9})"', request.headers.get("if-match", ""))
    if not version or int(version[1]) > 2147483647:
        raise WorkspaceError(428, "revision_required", "Send the investigation's current ETag in If-Match.")
    result = request.app.state.workspace_store.query_with_bytes("""
      SELECT evidence_investigation_update(:'session', :'csrf', :'tenant'::uuid, :'target'::uuid,
        :'revision'::integer, convert_from(decode($1, 'base64'), 'UTF8')::jsonb)
    """, data.model_dump_json(exclude_unset=True).encode("utf-8"), **auth,
        target=investigation_id, revision=version[1])
    if code := result.get("error"):
        if code == "revision_mismatch":
            raise WorkspaceError(412, code, "Reload the investigation before editing it.")
        reject(code)
    response.headers["ETag"] = f'"{result["revision"]}"'
    return record(investigation_id, tenant_id, "investigation", result)


@router.post("/investigations/{investigation_id}/queries", operation_id="submitQuery")
def save_query(request: Request, tenant_id: UUID, investigation_id: UUID, data: QueryInput):
    auth = editor_request(request, tenant_id)
    generator = request.app.state.generation
    payload = data.model_dump(mode="json", by_alias=True)
    payload["document_version_ids"].sort()
    prepared = mutate(request, auth, "save_query", investigation_id, payload)
    if "resource_id" in prepared:
        return prepared
    if data.mode == "generation" and (generator is None or prepared["generator"] != generator.provenance):
        unavailable()
    search_input = SearchInput(question=data.question, document_version_ids=data.document_version_ids,
                               method=data.retriever, index_revision_id=prepared["index_revision_id"])
    result = search(request, tenant_id, UUID(prepared["collection_id"]), search_input)
    hits = result["hits"]
    provenance = result["provenance"]
    ranked = {"index_revision_id": provenance["index_revision_id"], "manifest_sha256": provenance["manifest_sha256"],
              "hits": [{"chunk_id": hit["chunk_id"], "score": hit["score"]} for hit in hits]}
    if data.mode == "generation":
        if data.tools_enabled:
            keyring(request)
        pair = prepared["comparison_pair"]
        labels = prepared["version_labels"]

        def use_tool(action):
            tool, _, selector = action.partition(":")
            chunk = hits[int(selector) - 1]["chunk_id"] if tool == "fetch" else ""
            args = {"chunk_id": chunk} if tool == "fetch" else {"version_ids": pair} if tool == "compare" else {}
            rows = request.app.state.workspace_store.query("""
              BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
              SELECT coalesce(evidence_generation_tool(:'session', :'tenant'::uuid, :'collection'::uuid,
                :'revision'::uuid, :'versions'::uuid[], :'manifest', :'tool',
                nullif(:'chunk', '')::uuid), 'null');
              COMMIT;
            """, session=auth["session"], tenant=tenant_id, collection=prepared["collection_id"],
                revision=prepared["index_revision_id"], versions=uuid_array(data.document_version_ids),
                manifest=provenance["manifest_sha256"], tool=tool, chunk=chunk)
            return args, hits if tool == "search" and rows is not None else rows

        generated = generator.run(data.question, hits, labels, pair, data.tools_enabled, use_tool)
        hits = generated.pop("hits")
        if generated.pop("proposal_requested"):
            quotes = generated["quotes"]
            cited = {hit["chunk_id"]: hit for hit in hits}
            version_label = labels[cited[quotes[0]["chunk_id"]]["document_version_id"]]
            generated["proposal"] = keyring(request).create(tenant_id, prepared["actor"], {
                "title": f"Change note for {version_label}",
                "observed_change": "\n".join(quote["quote"] for quote in quotes),
                "verification_steps": ["Open each cited section and check the behavior in the selected version."],
                "limitations": "The excerpts require editor verification before use.",
                "section_ids": list(dict.fromkeys(cited[quote["chunk_id"]]["section_id"] for quote in quotes)),
            })
        ranked.update(generated)
        ranked["hits"] = [{"chunk_id": hit["chunk_id"], "score": hit["score"]} for hit in hits]
    return mutate(request, auth, "save_query", investigation_id, payload, ranked)


def unavailable():
    status, message = ERRORS["model_unavailable"]
    raise WorkspaceError(status, "model_unavailable", message)


@router.get("/collections/{collection_id}/active-generator", operation_id="getLocalGeneratorStatus")
def generator_status(request: Request, tenant_id: UUID, collection_id: UUID):
    session, _ = require_session(request)
    generator = request.app.state.generation
    row = request.app.state.workspace_store.query_with_bytes("""
      SELECT coalesce(evidence_generator_status(:'session', :'tenant'::uuid, :'collection'::uuid,
        convert_from(decode($1, 'base64'), 'UTF8')::jsonb), 'null'::jsonb)
    """, json.dumps(generator.provenance if generator else None).encode(),
        session=digest(session), tenant=tenant_id, collection=collection_id)
    if row is None:
        reject("not_found")
    return {**row, "runtime_ready": generator is not None}


@router.put("/collections/{collection_id}/active-generator", operation_id="enableLocalGenerator")
def enable_generator(request: Request, tenant_id: UUID, collection_id: UUID):
    auth = editor_request(request, tenant_id, idempotent=False)
    generator = request.app.state.generation
    if generator is None:
        unavailable()
    row = request.app.state.workspace_store.query_with_bytes("""
      SELECT evidence_enable_generator(:'session', :'csrf', :'tenant'::uuid, :'collection'::uuid,
        convert_from(decode($1, 'base64'), 'UTF8')::jsonb)
    """, json.dumps(generator.provenance).encode("utf-8"), **auth, collection=collection_id)
    if code := row.get("error"):
        reject(code)
    return {"id": row["id"]}


@router.get("/queries/{query_id}", operation_id="getQueryResult")
def query_result(request: Request, tenant_id: UUID, query_id: UUID):
    return read(request, tenant_id, query_id, "query")


@router.post("/queries/{query_id}/feedback", status_code=201, operation_id="submitFeedback")
def feedback(request: Request, tenant_id: UUID, query_id: UUID, data: FeedbackInput):
    return mutate(request, editor_request(request, tenant_id), "submit_feedback", query_id,
                  data.model_dump(mode="json"))


@router.post("/investigations/{investigation_id}/comparisons", operation_id="compareDocumentVersions")
def comparison(request: Request, tenant_id: UUID, investigation_id: UUID, data: ComparisonInput):
    return mutate(request, editor_request(request, tenant_id), "save_comparison", investigation_id,
                  data.model_dump(mode="json"))


@router.get("/comparisons/{comparison_id}", operation_id="getComparisonReport")
def comparison_report(request: Request, tenant_id: UUID, comparison_id: UUID):
    return record(comparison_id, tenant_id, "comparison", read(request, tenant_id, comparison_id, "comparison"))
