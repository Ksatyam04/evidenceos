"""Build a private hybrid revision under the local worker capability."""

from base64 import b64encode
import json

from backend.app.ingestion_worker import IngestionWorker
from backend.app.retrieval import CONFIG, MiniLM, ModelUnavailable, terms


class IndexWorker(IngestionWorker):
    def __init__(self, schema, worker_key, embedder=None):
        super().__init__(schema, worker_key)
        self.embedder = embedder or MiniLM()

    def claim(self):
        return self.store.query_with_bytes(
            "SELECT coalesce(evidence_claim_index(:'worker', convert_from(decode($1, 'base64'), 'UTF8')), 'null'::jsonb)",
            self.worker_key, worker=self.identity,
        )

    def finish(self, claim, payload):
        return self.store.query_with_bytes("""
          SELECT coalesce(evidence_finish_index(:'tenant'::uuid, :'job'::uuid, :'lease'::uuid,
            convert_from(decode($1, 'base64'), 'UTF8')::jsonb,
            convert_from(decode($2, 'base64'), 'UTF8')), 'null'::jsonb)
        """, json.dumps(payload, ensure_ascii=False).encode("utf-8"), self.worker_key,
            tenant=claim["tenant"], job=claim["job"], lease=claim["lease"])

    def process(self, claim):
        rows = claim["inputs"]
        try:
            vectors = self.embedder.encode([row["content"] for row in rows])
        except ModelUnavailable:
            return self.finish(claim, {"error": "model_unavailable"})
        chunks = [
            {
                "chunk_id": row["chunk_id"], "source_chunk_sha256": row["source_chunk_sha256"],
                "terms": terms(row["content"]), "embedding": b64encode(vector.tobytes()).decode("ascii"),
            }
            for row, vector in zip(rows, vectors, strict=True)
        ]
        return self.finish(claim, {"configuration": CONFIG, "chunks": chunks})
