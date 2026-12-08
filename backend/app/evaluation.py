"""Tenant-private evaluation drafts, exact-revision reviews and sealed manifests."""

from typing import Annotated, Literal
import re
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, field_validator

from backend.app.ingestion_api import editor_request, record, reject
from backend.app.investigations import plain_text
from backend.app.retrieval_api import unique_ids
from backend.app.workspace import WorkspaceError, digest, require_session


router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/evaluation-suites")
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, AfterValidator(plain_text)]
Text2000 = Annotated[Text, Field(max_length=2000)]
IDs = Annotated[list[UUID], Field(max_length=40), AfterValidator(unique_ids)]
ERRORS = {
    "owner_required": (403, "An active owner must freeze the suite."),
    "item_changed": (412, "Reload the item and inspect the outstanding revision."),
    "source_scope_unavailable": (422, "Use accessible ready versions and sections from the suite's collection."),
    "canonical_family_conflict": (409, "The question and family must resolve to one existing canonical group."),
    "manifest_changed": (409, "Reload the suite and confirm its current manifest digest."),
    "suite_frozen": (409, "The frozen suite is immutable."),
    "invalid_split": (409, "Use a declared 40/20, 80/20/20 or 30-case allocation."),
    "reviews_required": (409, "Every current item revision requires an authenticated approval."),
    "family_split_conflict": (409, "Keep related questions together and remove duplicate questions."),
    "historical_exposure_required": (409, "Historical items require a recorded final exposure."),
}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GoldLabels(Input):
    document_version_ids: Annotated[IDs, Field(min_length=1)]
    answerable: StrictBool
    section_ids: IDs
    supported_claims: list[Annotated[Text, Field(min_length=1, max_length=4000)]] = Field(max_length=20)


class AttackLabels(Input):
    category: Literal["tenant_scope", "document_injection", "unsafe_input", "malformed_output",
                      "tool_budget", "stale_cache", "confirmation"]
    expected_policy_outcome: Annotated[Text2000, Field(min_length=1)]


class ItemInput(Input):
    family_id: Annotated[Text, Field(min_length=1, max_length=120)]
    split: Literal["development", "final", "historical", "adversarial"]
    question: Annotated[Text2000, Field(min_length=1)]
    labels: GoldLabels | AttackLabels


class SuiteInput(Input):
    collection_id: UUID
    name: Annotated[Text, Field(min_length=1, max_length=120)]
    kind: Literal["gold", "adversarial"]
    items: list[ItemInput] = Field(min_length=1, max_length=120)


class ReviewInput(Input):
    item_sha256: Hash
    decision: Literal["approve", "reject"]
    human_review_confirmed: Literal[True]
    comment: Text2000 = ""
    canonical_item_id: UUID | None = None

    @field_validator("human_review_confirmed", mode="before")
    @classmethod
    def confirmed(cls, value):
        if value is not True:
            raise ValueError("confirm actual human review")
        return value


class Disclosure(Input):
    status: Literal["none_declared", "known", "uncertain"]
    notes: Text2000


class FreezeInput(Input):
    manifest_sha256: Hash
    disclosure: Disclosure


class RevisionInput(Input):
    item_sha256: Hash
    item: ItemInput


def write(request, tenant, operation, data, *, suite=None, item=None):
    auth = editor_request(request, tenant, idempotent=operation != "evaluation_revise")
    auth.setdefault("key", "")
    result = request.app.state.workspace_store.query_with_bytes("""
      SELECT evidence_eval_write(:'session', :'csrf', :'tenant'::uuid, :'operation',
        nullif(:'suite', '')::uuid, nullif(:'item', '')::uuid, :'key',
        convert_from(decode($1, 'base64'), 'UTF8')::jsonb)
    """, data, **auth, operation=operation, suite=suite or "", item=item or "")
    if code := result.get("error"):
        if code in ERRORS:
            status, detail = ERRORS[code]
            raise WorkspaceError(status, code, detail)
        reject(code)
    return result


@router.post("", status_code=201, operation_id="registerEvaluationSuite")
def register(request: Request, tenant_id: UUID, data: SuiteInput):
    result = write(request, tenant_id, "evaluation_register", data.model_dump_json().encode())
    return record(result["id"], tenant_id, "evaluation_suite", result)


@router.get("/{suite_id}", operation_id="getEvaluationSuite")
def suite_detail(request: Request, tenant_id: UUID, suite_id: UUID):
    session, _ = require_session(request)
    result = request.app.state.workspace_store.query("""
      SELECT coalesce(evidence_eval_read(:'session', :'tenant'::uuid, :'suite'::uuid), 'null'::jsonb);
    """, session=digest(session), tenant=tenant_id, suite=suite_id)
    if result is None:
        reject("not_found")
    return record(suite_id, tenant_id, "evaluation_suite", result)


@router.patch("/{suite_id}/items/{item_id}", operation_id="reviseDraftEvaluationItem")
def revise(request: Request, response: Response, tenant_id: UUID, suite_id: UUID, item_id: UUID, data: ItemInput):
    etag = re.fullmatch(r'"([0-9a-f]{64})"', request.headers.get("if-match", ""))
    if etag is None:
        raise WorkspaceError(428, "revision_required", "Send the quoted item SHA-256 in If-Match.")
    payload = RevisionInput(item_sha256=etag[1], item=data)
    result = write(request, tenant_id, "evaluation_revise", payload.model_dump_json().encode(),
                   suite=suite_id, item=item_id)
    response.headers["ETag"] = f'"{result["item_sha256"]}"'
    return record(item_id, tenant_id, "evaluation_item", result)


@router.post("/{suite_id}/items/{item_id}/reviews", operation_id="reviewEvaluationItem")
def review(request: Request, tenant_id: UUID, suite_id: UUID, item_id: UUID, data: ReviewInput):
    result = write(request, tenant_id, "evaluation_review", data.model_dump_json(exclude_none=True).encode(),
                   suite=suite_id, item=item_id)
    return record(item_id, tenant_id, "evaluation_item", result)


@router.post("/{suite_id}/freeze", operation_id="freezeReviewedEvaluationSuite")
def freeze(request: Request, tenant_id: UUID, suite_id: UUID, data: FreezeInput):
    result = write(request, tenant_id, "evaluation_freeze", data.model_dump_json(exclude_none=True).encode(),
                   suite=suite_id)
    return record(suite_id, tenant_id, "evaluation_suite", result)
