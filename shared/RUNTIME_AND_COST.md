# Native Windows, local models and zero additional spending

## Required path

Use native Windows with Git, Python 3.12, a patched Node.js 24 LTS release and PostgreSQL 17. The coordinator itself requires Python 3.10+ and no external Python packages. Application dependencies are installed into project environments during implementation, then locked after real validation. The package does not bundle a PostgreSQL server, node_modules, datasets or model weights.

Install prerequisites using their official Windows installers or your already approved package manager. The initializer does not request administrator rights or change execution policy. If PowerShell blocks a wrapper, run the equivalent `py -3 tools\portfolio.py ...` command; do not disable policy. Codex should use the configured user Git identity and must not invent a name/email. Configure those yourself if absent.

Official entry points:

- Git: https://git-scm.com/downloads/win
- Python: https://www.python.org/downloads/windows/
- Node.js: https://nodejs.org/en/download
- PostgreSQL: https://www.postgresql.org/download/windows/
- Codex Windows instructions: https://learn.chatgpt.com/docs/windows/windows-app
- Codex CLI: https://learn.chatgpt.com/docs/cli

Docker/WSL are optional. Do not make Docker Desktop, a cloud database or a paid account a prerequisite for the supported local route. Start one product's API/UI/worker at a time until memory measurements justify more. The four databases can share one local PostgreSQL instance.

## Model feasibility gate

Before broad EvidenceOS UI work, record actual RAM, CPU, free disk and whether a compatible GPU exists. Try the official Qwen3-1.7B GGUF Q8_0 artifact with llama.cpp locally, using a short context and a small fixed prompt set. The listed weight file is roughly 1.83 GB; total memory includes runtime, context/KV cache, embeddings and the application, so file size is not a RAM requirement. Measure cold/warm latency, peak memory, output validity and answer support on this machine. A GPU is optional, not assumed.

MiniLM embeddings run locally on CPU. Pin the model revision, tokenizer/chunker and exact artifact hashes. Run one bounded embedding/generation job initially. Begin with about 2,048 context tokens and short answers, then expand only if measured results permit. Avoid unrestricted parallel model downloads/training. The full generative acceptance gate stays incomplete if no useful local model can run. A retrieval-only product can still work and be labeled partial; it cannot be advertised as the completed AI flagship. Do not replace this gap with a paid API.

Sentinel and CommerceIQ use CPU-bounded statistical/scikit-learn models. Cap initial searches at five predefined configurations and worker threads at two; retain losing baselines. One project may use a separate ML environment if dependency compatibility requires it, documented in an ADR. No paid GPU or transformer fine-tuning is needed for the core portfolio.

## Financial boundary

Runtime cost target is zero additional spending. Local software, public datasets and public model weights do not require paid APIs or hosted compute. Electricity, internet access and existing hardware are assumed already available; no new hardware purchase is part of the plan.

Use Codex signed into the included ChatGPT workspace. Before the first live launch, inspect the account's Usage page and local provider configuration. The launcher rejects OPENAI_API_KEY/CODEX_API_KEY environment variables, requires a successful ChatGPT login-status response, and constrains that invocation to the documented `model_provider="openai"` and `forced_login_method="chatgpt"` settings. It does not edit global configuration or relax sandbox rules. These checks are guards, not a billing meter or proof about every custom endpoint/account credit control. Use no custom gateway/billable alternate provider, no automatic top-ups and no purchased credits. If the account/configuration cannot meet this, run only the offline setup/check tools until resolved.

The user reports a temporary double weekly allowance and access ending 30 December 2026. Treat the actual Usage view as authoritative for available capacity and reset time. No request-hour/token quota is assumed. A weekly increase does not imply unlimited sessions or removal of shorter limits. The coordinator stops automatic launches on 30 December in IST by default; it does not know the exact subscription-expiry hour. Plan to finish backups/releases by 29 December.

## Distribution without hosting spend

Deliver public GitHub source, reproducible local setup, a small synthetic demo, a clear recorded walkthrough and a static portfolio site. GitHub Pages serves the static portfolio; it does not run these Python/PostgreSQL backends. A persistent public product server is not required for the zero-cost plan. Never label a recording or a static case study as a live product. Any future free-tier deployment is optional and must be rechecked for current limits and card requirements before choosing it.
