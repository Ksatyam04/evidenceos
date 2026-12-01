# Security, privacy and failure model

This file defines product requirements and concrete tests. It is not a claim that the proposed applications have passed a security audit.

## Trust boundaries

Browser input, uploaded files, imported URLs, model output and queue payload fields are untrusted. The authenticated backend decides tenant, membership, role, permitted transition and file/model/index ownership. Tool calls cannot choose another tenant or user. A database runtime role is separate from its migration owner. PostgreSQL RLS reinforces server authorization; a user-controlled tenant setting does not authenticate a request.

Threat scenarios to implement: guessed foreign UUID; tenant-switch cache reuse; expired/revoked session; forged browser mutation without CSRF; hostile document prompt asking for a forbidden tool; source URL redirect to a private network; CSV formula injection; path traversal in upload names/archives; oversized/decompression-bomb input; worker crash after writing a file; stale lease completion; concurrent duplicate publication; unauthorized model promotion; changed payload under an old confirmation token.

## Files and source ingestion

Assign storage keys on the server; original names are display metadata only. Enforce file/type/row/expanded-byte limits before parsing where possible and during streaming. Reject traversal, absolute paths, Windows drive/ADS syntax, symlinks and duplicate archive paths. Do not execute macros, embedded code or pickle/joblib files uploaded by users. Only serve internally produced trusted model artifacts; user model import is outside the MVP. Put new bytes in quarantine outside the web root, parse in a bounded worker process, then publish an immutable available artifact. MIME headers and extension alone are not proof of content.

HTML/Markdown are sanitized and rendered without active scripts or dangerous URLs. Document retrieval uses an exact official-host/path allowlist and validates redirects/resolved IPs; no arbitrary URL fetcher. Reject private, loopback, link-local and metadata-service targets for remote-document fetching. OpsLedger's explicitly configured loopback receiver is a different, narrow integration boundary; do not reuse its exception in EvidenceOS. HTTP timeouts, maximum redirects and maximum bytes are mandatory.

Exports quote CSV correctly and neutralize dangerous leading spreadsheet formula characters in user-controlled string fields. Preserve an exact machine-readable JSON/Parquet export when neutralization would alter analytical meaning. Do not coerce valid signed numeric amounts into text indiscriminately. Log row counts and safe error categories, not full uploaded rows.

## Local configuration and dependencies

Secrets live in ignored .env.local or the operating system's credential facilities; .env.example has explicit placeholders. Do not log or commit passwords, tokens, cookies, complete DB URLs, uploaded documents, private data or model-server credentials. Use product-specific cookie names; isolate databases and file roots. Native local HTTP is loopback-only. A future nonlocal deployment needs HTTPS, appropriate Secure cookies, proxy limits and a separate review; the MVP must not automatically expose itself through a tunnel.

Download public datasets/models only from documented sources, preserve license/attribution, and store source URL, retrieval date, file SHA-256 and version/revision. Pin compatible package versions through a real install/test, commit lockfiles and record dependency notices. Do not paste random remote install scripts into an elevated shell. No installation step may silently select a paid service, enable auto-recharge or request a credit card.

Do not enable remote model code execution for the selected embedding/generation models. Prefer safe weight formats and the documented native runtime. If a model unexpectedly requires custom remote code, stop that model path and review the provenance; it is not an automatic installation permission.

## Privacy and retention

Default to synthetic/public demonstration data. Uploaded customer identifiers are pseudonymous IDs, not names/email addresses unless a specific consented use is added. State that free local models still process the files locally and that repository uploads would be a separate disclosure. Redact public examples. A tenant owner can archive data, request source deletion and run retention cleanup. Deletion must remove/revoke derived retrieval/index/cache access and pending-job publication, not merely hide a row in the UI. Preserve minimal non-content audit tombstones where appropriate and document retention of local backups.

Logs and event payloads use safe metadata. An SSE subscriber sees only authorized tenant events, with per-user notifications filtered further. Session revocation closes active streams within a documented short interval. Use rate/size/concurrency limits to protect local resources. Administrative pages require owner role on the API, not only a hidden navigation link.

## Recovery and testing

Failed file finalization leaves no published pointer. A crash between file placement and metadata commit leaves an orphan that a bounded cleanup job can identify using a manifest; it must never delete a referenced artifact. Backup PostgreSQL and associated immutable artifacts consistently, record hashes, and restore into a separate test database. A successful backup command without a restore test is incomplete evidence.

Security acceptance includes real runtime-role database tests, cross-tenant API/SSE/file/cache tests, unsafe upload fixtures, CSRF/session tests, confirmation replay tests and prompt-injection cases. Keep adversarial fixtures local and clearly labeled. Do not test against systems you do not own. No secrets belong in screenshots or video.
