"""Run bounded local parsing under a fenced PostgreSQL ingestion lease."""

from base64 import b64decode
from hashlib import sha256
import json
from time import sleep
from uuid import uuid4

from backend.app.upload_parser import PARSER_REVISION, UploadRejected, parse_upload
from backend.app.workspace import WorkspaceStore


class LeaseLost(Exception):
    """The worker no longer owns the job and must discard local results."""


class IngestionWorker:
    def __init__(self, schema, worker_key):
        self.store = WorkspaceStore(schema)
        self.worker_key = worker_key.encode("ascii")
        self.identity = str(uuid4())

    def claim(self):
        return self.store.query_with_bytes(
            "SELECT evidence_claim_ingestion(:'worker', convert_from(decode($1, 'base64'), 'UTF8'))",
            self.worker_key, worker=self.identity,
        )

    def step(self, claim, step, data=None):
        if data is None:
            data = {}
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        valid = self.store.query_with_bytes("""
          SELECT to_jsonb(evidence_step_ingestion(:'tenant'::uuid, :'job'::uuid, :'lease'::uuid, :'step',
            convert_from(decode($1, 'base64'), 'UTF8')::jsonb,
            convert_from(decode($2, 'base64'), 'UTF8')))
          """, payload, self.worker_key,
          tenant=claim["tenant"], job=claim["job"], lease=claim["lease"], step=step)
        if not valid:
            raise LeaseLost

    def process(self, claim):
        try:
            self.publish(claim)
        except UploadRejected as exc:
            self.step(claim, "failed", {"error_code": str(exc)})

    def publish(self, claim):
        payload = b64decode(claim["content"]) if claim["content"] else b""
        if sha256(payload).hexdigest() != claim["hash"]:
            raise UploadRejected("source_integrity")
        if claim["parser_revision"] != PARSER_REVISION:
            raise UploadRejected("parser_revision_unavailable")
        parsed = parse_upload(
            claim["filename"], payload, rights_confirmed=True, source_notice=claim["notice"],
            before_chunking=lambda: self.step(claim, "chunking"),
        )
        self.step(claim, "publishing")
        self.step(claim, "ready", {
            "hash": parsed.source_sha256, "parser_revision": parsed.parser_revision,
            "chunker_revision": parsed.chunker_revision, "tokenizer_revision": "whitespace-v1",
            "format": parsed.format, "truncated": parsed.truncated,
            "sections": [(s.anchor, s.heading, s.content) for s in parsed.sections],
            "chunks": [(c.section_ordinal, c.content, max(1, len(c.content.split()))) for c in parsed.chunks],
        })

    def run_once(self):
        claim = self.claim()
        if claim is None:
            return False
        if not claim.get("settled"):
            try:
                self.process(claim)
            except LeaseLost:
                pass
        return True

    def run(self):
        while True:
            if not self.run_once():
                sleep(1)
