"""Editor-owned proposals and explicit confirmation for exact draft bytes."""

import hmac
import json
import re
from hashlib import sha256
from time import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from backend.app.ingestion_api import editor_request, record, reject
from backend.app.upload_parser import NON_TEXT_CHARACTERS
from backend.app.workspace import WorkspaceError, digest, require_session

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}")
KEY_VERSION = re.compile(r"[A-Za-z0-9_-]{1,32}")
ERRORS = {
    "confirmation_mismatch": (409, "The confirmation does not match the exact proposal."),
    "proposal_confirmed": (409, "This proposal already has a confirmed draft."),
    "proposal_expired": (409, "This proposal expired. Prepare a new proposal to confirm a draft."),
    "investigation_archived": (409, "This investigation is archived."),
    "invalid_citations": (422, "Cite passages from the exact saved query."),
    "signing_key_unavailable": (409, "The proposal's signing key is unavailable."),
}


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class NoteKeys:
    def __init__(self, active, keys):
        if active not in keys or any(not KEY_VERSION.fullmatch(name) or len(key) < 32
                                     for name, key in keys.items()):
            raise ValueError("Invalid note signing keys")
        self.active = active
        self.keys = keys

    def sign(self, *, tenant, actor, proposal, content_hash, version, expiry):
        key = self.keys.get(version)
        if key is None:
            fail("signing_key_unavailable")
        message = canonical_json(["evidenceos.confirm-draft.v1", version, str(tenant), str(actor),
                                  str(proposal), content_hash, expiry])
        return hmac.new(key, message.encode("utf-8"), sha256).hexdigest()

    def create(self, tenant, actor, payload):
        exact = canonical_json(payload)
        proposal, expiry, content_hash = uuid4(), int(time()) + 600, digest(exact)
        signed = self.sign(tenant=tenant, actor=actor, proposal=proposal, content_hash=content_hash,
                           version=self.active, expiry=expiry)
        return {"id": str(proposal), "canonical_payload": exact, "content_sha256": content_hash,
                "token_sha256": digest(signed), "signing_key_version": self.active, "expiry": expiry}

    def rederive(self, row):
        token = self.sign(tenant=row["tenant_id"], actor=row["actor"], proposal=row["id"],
                          content_hash=row["content_sha256"], version=row["signing_key_version"],
                          expiry=row["expiry"])
        if not hmac.compare_digest(digest(token), row["token_sha256"]):
            fail("signing_key_unavailable")
        return token


class NoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=240)
    observed_change: str = Field(min_length=1, max_length=12000)
    verification_steps: list[str] = Field(min_length=1, max_length=20)
    limitations: str = Field(max_length=4000)
    section_ids: list[UUID] = Field(min_length=1, max_length=40)

    @field_validator("title", "observed_change", "limitations")
    @classmethod
    def plain(cls, value):
        if NON_TEXT_CHARACTERS.search(value):
            raise ValueError("invalid text")
        return value

    @field_validator("verification_steps")
    @classmethod
    def steps(cls, values):
        if any(not 1 <= len(value) <= 2000 for value in values):
            raise ValueError("invalid verification step")
        return [cls.plain(value) for value in values]

    @field_validator("section_ids")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("duplicate section")
        return values


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    user_confirmed: StrictBool

    @field_validator("user_confirmed")
    @classmethod
    def explicitly_confirmed(cls, value):
        if not value:
            raise ValueError("explicit confirmation is required")
        return value


def fail(code):
    if code in ERRORS:
        status, message = ERRORS[code]
        raise WorkspaceError(status, code, message)
    reject(code)


def keyring(request):
    ring = request.app.state.note_keys
    if ring is None:
        fail("signing_key_unavailable")
    return ring


def read_note(request, session, tenant, target, kind):
    row = request.app.state.workspace_store.query("""
      BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
      SELECT coalesce(evidence_note_read(:'session', :'tenant'::uuid, :'target'::uuid, :'kind'), 'null');
      COMMIT;
    """, session=session, tenant=tenant, target=target, kind=kind)
    if row is None:
        fail("not_found")
    return row


def write_note(request, auth, target, action, payload):
    result = request.app.state.workspace_store.query_with_bytes("""
      SELECT evidence_note_write(:'session', :'csrf', :'tenant'::uuid, :'target'::uuid, :'key',
        :'action', convert_from(decode($1, 'base64'), 'UTF8')::jsonb)
    """, canonical_json(payload).encode("utf-8"), **auth, target=target, action=action)
    if code := result.get("error"):
        fail(code)
    return result


def proposal_response(request, row):
    token = keyring(request).rederive(row)
    return {key: row[key] for key in ("id", "tenant_id", "canonical_payload", "content_sha256",
            "expires_at", "status", "signing_key_version", "query_id")} | {
        "payload": json.loads(row["canonical_payload"]), "confirmation_token": token,
    }


@router.post("/queries/{query_id}/note-proposals", status_code=201, operation_id="prepareNoteProposal")
def prepare(request: Request, tenant_id: UUID, query_id: UUID, data: NoteInput):
    auth = editor_request(request, tenant_id)
    _, identity = require_session(request)
    payload = keyring(request).create(tenant_id, identity["user"]["id"], data.model_dump(mode="json"))
    if len(payload["canonical_payload"].encode("utf-8")) > 65536:
        fail("invalid_input")
    result = write_note(request, auth, query_id, "prepare_note", payload)
    return proposal_response(request, read_note(request, auth["session"], tenant_id, result["proposal_id"], "proposal"))


@router.get("/note-proposals/{proposal_id}", operation_id="getNoteProposal")
def proposal(request: Request, tenant_id: UUID, proposal_id: UUID):
    session, _ = require_session(request)
    return proposal_response(request, read_note(request, digest(session), tenant_id, proposal_id, "proposal"))


@router.post("/note-proposals/{proposal_id}/confirm", status_code=201, operation_id="confirmDraftNote")
def confirm(request: Request, tenant_id: UUID, proposal_id: UUID, data: Confirmation):
    auth = editor_request(request, tenant_id)
    row = read_note(request, auth["session"], tenant_id, proposal_id, "proposal")
    expected = keyring(request).rederive(row)
    # Bind the fields used for signature verification to the proposal under its transaction lock.
    presented = digest(data.confirmation_token)
    if not hmac.compare_digest(data.confirmation_token, expected):
        fail("confirmation_mismatch")
    return write_note(request, auth, proposal_id, "confirm_note", {
        "content_sha256": data.content_sha256, "token_sha256": presented, "user_confirmed": True,
        "signing_key_version": row["signing_key_version"], "expiry": row["expiry"],
    })


@router.get("/change-notes/{note_id}", operation_id="getDraftNote")
def draft(request: Request, tenant_id: UUID, note_id: UUID):
    session, _ = require_session(request)
    return record(note_id, tenant_id, "change_note", read_note(request, digest(session), tenant_id, note_id, "note"))
