# E06 local hybrid retrieval

## Stage the model

Install `backend/requirements.txt` into the project Python 3.12 environment. Place the two files from the model publisher in the ignored `.cache/retrieval/minilm` directory. Both files come from revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` under Apache-2.0. [Pinned model repository and license](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41).

| Local filename | SHA-256 |
| --- | --- |
| [model.onnx](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/onnx/model.onnx) | `6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452` |
| [tokenizer.json](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/blob/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/tokenizer.json) | `be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037` |

The API and worker check both digests and the ONNX Runtime, tokenizers and NumPy versions at first load. Inference runs on CPU without network access. Keep the weights and tokenizer in the local cache and retain the upstream notice. Missing or mismatched prerequisites fail the build or return `model_unavailable` for a dense or fused search. BM25 can read an existing compatible index without loading MiniLM.

## Build, promote and search

Use the authenticated same-origin workspace session and the routes in [API.yaml](../API.yaml). In the steps below, the collection route is `/api/v1/tenants/{tenant_id}/collections/{collection_id}`.

1. Upload a document or version and wait for its source to become ready.
2. Use `GET /indexes` on the collection route to find the `embedding_model_id` and `chunker_revision`. As an editor or owner, send those fields and the chosen `document_version_ids` to `POST /indexes`. Include a session CSRF token and an idempotency key.
3. Poll `GET /api/v1/tenants/{tenant_id}/jobs/{job_id}` with the returned job ID. A succeeded job records a ready `index_revision_id`. Builds are limited to 500 source versions and 2,000 chunks. Index builds use job polling. Document ingestion retains its existing progress stream and cancellation controls.
4. As an owner, send `{"index_revision_id":"<ready revision UUID>"}` to `PUT /active-index` with CSRF and a new idempotency key. A rejected promotion leaves the prior revision searchable.
5. Send `POST /search` with `question`, 1 to 40 distinct `document_version_ids`, and `method` set to `bm25`, `dense` or `rrf`. The optional `index_revision_id` pins a ready, active or superseded revision within the collection. The optional `limit` defaults to 5 and is bounded at 20. A missing, deleted or unindexed requested version rejects the whole scope. Use the returned version ID and section ID to locate the exact passage with `GET /api/v1/tenants/{tenant_id}/versions/{version_id}/source`.

BM25 uses NFKC and case-folded word tokens, with k1 1.2 and b 0.75. Dense search uses 384-dimensional, mean-pooled, normalized MiniLM vectors and cosine similarity. The tokenizer processes up to 256 wordpieces per input. RRF combines the first 50 hits per baseline using k 60. Ties break by stored chunk UUID. Responses include source hashes, parser/chunker/tokenizer provenance, model and runtime pins, and the hashes of the corpus, manifest and derived artifact. These are ranked passages. No language model response or relevance threshold is applied.

## Verify

Run `python -m scripts.project smoke` on the existing native PostgreSQL service. The E06 check uploads original synthetic versions through HTTP, builds with real MiniLM, compares repeated searches and independent builds, and checks ranking, exact source resolution, role boundaries and lease recovery. It rejects incomplete or malformed builds, then alters a replacement artifact and a citation anchor in the disposable schema to verify that promotion rejects both. It also forces the audit insert to fail after the active revision updates, verifies that the previous revision still returns identical hits and retries the promotion successfully with the same idempotency key. Relevance metrics and human reviews follow the [evaluation contract](../ML_EVALUATION.md).

The full `python -m scripts.project verify` command gives smoke up to five minutes for disposable schema setup, HTTP checks and CPU inference. Its private manifest records whether the real MiniLM check passed on synthetic source data.
