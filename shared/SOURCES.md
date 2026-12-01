# Primary source register

Primary sources and official implementation references for this revision. Data, model and Codex capability facts were checked on 30 November 2026; implementers must verify the library documentation for the exact versions they install. Product design, scope, acceptance budgets and sequencing are recommendations, not findings claimed by the sources. The earlier job-market research is intentionally not repeated.

## Data and local models

| Source | Use and important limit | URL |
|---|---|---|
| UCI Online Retail II | Optional historical transaction benchmark; cancellation/missing-customer handling, two workbook periods, CC BY 4.0 attribution; not proof of current business demand/profit | https://archive.ics.uci.edu/dataset/502/online+retail+ii |
| UCI hydraulic condition monitoring | 2,205 cycles of 60 seconds from a test rig, documented rates/units/component labels and stable flag; not fleet/RUL evidence | https://archive.ics.uci.edu/dataset/447/condition+monitoring+of+hydraulic+systems |
| PostgreSQL 16 manual | Controlled reference corpus for evidence/version comparisons | https://www.postgresql.org/docs/16/ |
| PostgreSQL 17 manual | Controlled reference corpus and implemented database reference | https://www.postgresql.org/docs/17/ |
| PostgreSQL license | Preserve source attribution and applicable notice | https://www.postgresql.org/about/licence/ |
| all-MiniLM-L6-v2 model card | Local 384-dimensional sentence embeddings; Apache-2.0 model card, pin revision and tokenizer | https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2 |
| Qwen3-1.7B-GGUF official repository | Candidate local generation model, Apache-2.0; real hardware/quality trial required | https://huggingface.co/Qwen/Qwen3-1.7B-GGUF |
| Official Q8_0 artifact | Approximately 1.83 GB weight file; total runtime memory is larger | https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/blob/main/Qwen3-1.7B-Q8_0.gguf |
| llama.cpp build/runtime | Local CPU/native build and serving instructions; use current verified flags | https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md |
| llama.cpp grammars | Structured generation constraints have a supported subset; validate on server too | https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md |

Observed Qwen file SHA-256 on the source page: `061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a`. This is source metadata, not a locally downloaded/verified artifact in this ZIP. Freeze a reviewed revision and verify downloaded bytes before use. Do not silently substitute an unofficial quantization with a different provenance.

## Engineering, evaluation and UI

| Topic | Primary reference |
|---|---|
| PostgreSQL locking/SKIP LOCKED | https://www.postgresql.org/docs/17/sql-select.html |
| PostgreSQL row security | https://www.postgresql.org/docs/17/ddl-rowsecurity.html |
| Transactional outbox | https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html |
| Leakage and pipelines | https://scikit-learn.org/stable/common_pitfalls.html |
| Temporal splitting | https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html |
| Ridge | https://scikit-learn.org/stable/modules/generated/sklearn.linear_model.Ridge.html |
| Logistic regression | https://scikit-learn.org/stable/modules/linear_model.html#logistic-regression |
| K-means | https://scikit-learn.org/stable/modules/clustering.html#k-means |
| Isolation Forest | https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.IsolationForest.html |
| SSE and Last-Event-ID | https://html.spec.whatwg.org/multipage/server-sent-events.html |
| SSE browser usage | https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events |
| File upload security | https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html |
| CSRF | https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html |
| CSV injection | https://owasp.org/www-community/attacks/CSV_Injection |
| Prompt injection | https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html |
| WCAG contrast | https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum |
| Playwright | https://playwright.dev/docs/intro |
| React | https://react.dev/learn |
| FastAPI | https://fastapi.tiangolo.com/ |
| DuckDB | https://duckdb.org/docs/stable/ |
| Node release status | https://nodejs.org/en/about/previous-releases |

Consult the relevant official version when implementing. Library versions and browser/runtime flags can change; package design is not an excuse to install unverified incompatible dependencies. Exact pins are recorded only after actual installation/testing.

## OpenAI execution and distribution

Local Codex help and the cached official manual were checked first; official current pages were used to confirm the relevant behavior. No user account, eligibility, remaining allowance or Windows installation was inspected here.

| Capability | Reference and boundary |
|---|---|
| Goal Mode | https://learn.chatgpt.com/docs/long-running-work — `/goal` on supported interactive desktop/CLI/IDE surfaces; goals do not expand permissions |
| CLI commands | https://learn.chatgpt.com/docs/developer-commands?surface=cli — installed `codex --help` / `codex exec --help` also checked |
| Noninteractive work | https://learn.chatgpt.com/docs/non-interactive-mode — `codex exec`, JSON events, stdin prompt; distinct from interactive Goal Mode |
| AGENTS | https://learn.chatgpt.com/docs/agent-configuration/agents-md |
| Worktrees | https://learn.chatgpt.com/docs/environments/git-worktrees |
| Scheduled tasks | https://learn.chatgpt.com/docs/automations — desktop local availability requires machine/app; web cannot directly edit an arbitrary local folder; CLI has no Scheduled UI |
| Windows | https://learn.chatgpt.com/docs/windows/windows-app |
| Business limits/promotion | https://help.openai.com/en/articles/12003714-chatgpt-business-models-and-limits — eligible new workspaces have temporary double weekly usage; Standard five-hour usage limits remain; actual Usage/account settings govern |
| Work/Codex authentication | https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex — use included ChatGPT sign-in, not API-key billing for this plan |
| GitHub Pages | https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages — static hosting, public-repository free option; not a backend host |
| GitHub Actions billing | https://docs.github.com/en/billing/concepts/product-billing/github-actions — standard public runners are free; larger runners/storage can differ, so avoid paid choices |

Dataset/model/software notices belong in each eventual repository. Public data and open-source tools do not establish that every downstream claim is valid; sampling, leakage, scope and evaluation remain the implementer's responsibility.

## Six-role alignment references

Reviewed 30 November 2026. These support terminology and implementation practice, not a new India hiring-demand ranking.

- Database development title examples: https://www.onetonline.org/link/summary/15-1243.00
- PostgreSQL plan interpretation: https://www.postgresql.org/docs/17/using-explain.html
- PostgreSQL window semantics: https://www.postgresql.org/docs/17/tutorial-window.html
- DuckDB profiling: https://duckdb.org/docs/stable/dev/profiling

See shared/ROLE_TARGETING.md and shared/SQL_ENGINEERING_EVIDENCE.md for the applied design judgments.
