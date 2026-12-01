# Six milestones toward a complete product

## M0 — executable foundation: E00–E01

Inventory the actual Windows environment, port conflicts, PostgreSQL and CPU/RAM. Bootstrap React/FastAPI packages, locks, settings and planned commands. Establish real parser/auth-contract fixtures, task records and a reproducible smoke path. Acceptance requires commands with meaningful behavior and explicit unmet-service errors; no stub may return success for an unimplemented gate.

Immediately after E01, run E08 as an early stage-0 feasibility branch with explicit priority. M3 later uses this result. A hardware blocker can coexist with ready parser/UI/registry work; it cannot turn the full-AI release green.

## M1 — authenticated dynamic ingestion: E02–E05

Apply shared core then domain migrations. Enforce owner/editor/viewer permissions, CSRF and tenant ownership. Upload a previously unseen document, add a version and follow durable progress through the browser. Reject malicious/oversized input. Recover a leased worker after a crash without duplicate versions. Two tenants must not read each other’s documents, jobs, events or storage. A failed ingestion leaves existing searchable content usable.

## M2 — useful retrieval workspace: E06–E07

Implement versioned BM25/dense/RRF indexes, saved investigations, evidence drawers, comparison reports and feedback. Promote complete indexes atomically; pin query provenance. A new uploaded version must change available evidence without a code edit. Show loading, offline, failed and deleted-source states. An actual browser journey must reach database-backed saved results rather than a simulated dashboard.

## M3 — evaluated local-model integration: E08–E09

Measure the Qwen/llama.cpp trial before activation. Generate structured claims from selected evidence, validate citations and expose abstention. Implement the optional three-call workflow across four permitted tools. Its draft proposal requires explicit editor confirmation outside the model loop. Verify exact-content binding, idempotent replay and revoked permissions. Hardware failure preserves the retrieval product but blocks full LLM coverage.

## M4 — trustworthy evaluation registry: E10–E12

Require actual review of 60 questions, split 40 development/20 final. Record all versions and resource conditions. Compare retrievers/generator behavior, inspect development failures and run the separate 30-case attack suite with fixture and real-model outcomes distinguished. Freeze the chosen configuration and unseal the final test once. Report actual counts, metrics and uncertainties; never tune on final results while preserving an untouched-test claim.

E11/E12 and the E13 release task are stage 2, within the coordinator's default MVP cap. Their evaluation work is part of full AI-product acceptance. Only later expansion to 120 questions and a genuinely fresh final set is advanced scope.

## M5 — reproducible Windows product: E13

Run clean setup, migrations, seed, worker, API, UI, tests and a real fresh-document demonstration. Package accurate docs, source notices, limitations, logs and measured results. Verify deletion/cache revocation and backup assumptions. A complete dynamic retrieval release may pass this gate with partial LLM coverage; the full AI-product designation additionally requires M3/M4 generation and evaluation evidence. External publication is separate.

Ready independent work may proceed across these milestones. For example, the UI and evaluation registry can advance during a blocked model download. Record blockers precisely rather than switching to unrelated features. Reference engineering does not wait for personal mastery; independent exercises and real human review remain protected. Expand to 120 total questions and a fresh final set only as a later declared experiment, retaining prior tests as consumed history.
