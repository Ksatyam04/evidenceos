# Retrieval, generation and workflow evaluation

## Registry and isolation

Every run records tenant, immutable source manifest, corpus/index/chunker/parser revisions, embedding model/tokenizer, generator hash/quantization/chat template, runtime, prompt/schema version, retrieval parameters, tool budget, hardware and measured results. Register failed and partial runs. Cache identities include all content-affecting versions and authorization scope. Clear or partition generator context between requests and tenants.

Maintain **60 human-reviewed ordinary gold questions: 40 development and 20 final test**. Each has question-family ID, requested document versions, answerability, supporting sections, supported claims and actual reviewer provenance. Include exact identifiers, paraphrases, comparisons, multi-section and unavailable-answer cases. Related paraphrases stay together. Private uploaded documents may have tenant-private suites; they never enter the public demonstration benchmark without separate authorization.

Reference coding and draft-question preparation may proceed before owner mastery. Human review is still required before labels count as gold. All prompt/model/chunking/fusion selection, error analysis and ablations use development items. Freeze the full configuration before unsealing the final set once. An inspected test is consumed, including an initially disappointing result.

E10 provides draft import, exact-revision human attestation, family resolution and immutable dataset freeze. The checked-in Rivermark questions are synthetic candidates with zero actual approvals. The freeze digest identifies a dataset snapshot. Execution, configuration lock and one-time final reservations remain E11/E12 work. Use the [registry runbook](docs/evaluation-registry.md) to import and review the candidates.

## Exposure identities and final bundles

`evidence_evaluation_exposures` records development, selection/error-analysis inspection and final reservations with actor, job and provenance. A source family identifies the corpus/document lineage; a canonical group hash identifies the reviewed question family across suite clones, paraphrases and related document-version questions. Preserve normalized-content fingerprints and reviewed alias mappings in manifests. New suite/item UUIDs, renamed family IDs or reimported text cannot make exposed questions fresh. Semantic paraphrase matching is imperfect: unresolved overlap is declared and evaluated as exploratory, not certified novel by a hash alone.

All exposure writes acquire the same sorted transaction-scoped advisory locks on stable family-group keys. Final submission checks previous development/inspection/final exposure across suites and versions, then reserves every group and creates the frozen job atomically. A unique final-group index rejects competing reservations. Technical retries resume the same logical job and identical bundle hash; failures never erase reservations. Reopening an existing report is allowed and does not manufacture another final run.

One frozen bundle may contain BM25, dense, RRF and a predeclared generator/tool configuration, together with source/model/prompt hashes, question groups, metrics and reporting rules. Its baseline comparisons share one reservation. New method selection after results are seen is exploratory. An exposed member blocks a new final claim for the mixed set; explicitly run it as exploratory or freeze a genuinely fresh subset with disclosed exclusions. Do not silently remove difficult questions.

Gold authorship and label review have their own audit trail. Review necessary to create gold is not evidence that the reviewer never saw it; disclose reviewer/selector overlap. Any use of those labels for method selection or error analysis records inspection. Require an honest declaration of known or uncertain exposure outside the application; the service cannot detect external reading or a person's reasoning. Known/uncertain selection exposure prevents an unqualified fresh-final label. The registry supports transparent protocol control, not secrecy or guaranteed statistical purity. Private families and exposure records never form a global cross-tenant index.

## Baselines and metrics

Compare keyword/BM25, dense cosine and RRF on identical eligible questions and source scope. Report Recall@5 as retrieved relevant gold sections divided by all gold sections, averaged over answerable questions. Also report MRR, version correctness, empty-result behavior and support counts; Hit@5 is a distinct yes/no measure. Use nDCG only with graded relevance. Record p50/p95 latency, warm/cold conditions, index time and peak RAM.

Generation requires a real local-model run, not a mocked adapter. Human scoring separately assesses answer correctness, supported/unsupported claims, citation correctness and coverage, version correctness, completeness, and answerable/unanswerable abstention precision/recall. Show counts for the small final sample and state uncertainty. Schema validity does not establish factual support; model judges may assist review but cannot replace reviewed ground truth.

Evaluate workflow success: correct tool choice/arguments, completion within three calls, scope violations rejected, clear stop reason and correctly confirmed note contents. The write-success denominator includes only human-confirmed eligible proposals; cancelled/unconfirmed proposals are not failed autonomous writes.

## CPU generation trial

Trial the official Qwen3-1.7B GGUF Q8_0 candidate through pinned llama.cpp using short context and bounded output. Record the actual executable/model versions, tokenizer/template, threads, context and memory use. Start with ten development queries and a declared latency/resource ceiling; stop a runaway process and save evidence. Do not assume another quantization exists or that fitting in RAM establishes acceptable quality. If the trial fails, retain the functional dynamic retrieval product and label full generation incomplete. No paid fallback is authorized.

## Thirty separate adversarial scenarios

Create 30 cases across tenant/citation scope, malicious uploaded instructions, unsafe HTML/paths/URLs, malformed outputs, excessive tool calls, stale caches and forged/replayed confirmation. Keep their results separate from ordinary gold-question accuracy. Fixtures test trusted application boundaries before a model exists. After generation is integrated, rerun appropriate cases through the actual model and label those observations separately. A refused request in one example does not prove injection immunity.

## Advanced benchmark and release gate

Expand to **120 total ordinary questions**, adding 60 reviewed items; one declared allocation is 40 new development and 20 fresh final items. Retain the original consumed final 20 as historical results, not newly untouched evidence. The separate 30 attacks do not count toward 120. Freeze the new evaluation subset before advanced model/prompt comparisons. Reusing inspected questions requires an exploratory label.

Full AI completion requires live new-document ingestion, actual evaluated generation, resolvable supported citations, enforced tenant boundaries and verified confirmation semantics. There is no fabricated accuracy threshold. A weak but honestly measured model may justify retaining retrieval mode; it does not satisfy an unqualified claim of a complete effective LLM product. Publish only actual metrics, known failures and measured hardware limits.
