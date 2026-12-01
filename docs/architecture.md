# EvidenceOS architecture

The E00 doctor is a standalone Python command with no application dependencies. It reads native Windows inventory, checks the configured loopback ports and queries read-only PostgreSQL catalog metadata with the existing migration and runtime identities. The [Windows setup notes](windows-setup.md) record the verified environment.

## Product design

```mermaid
flowchart LR
    node0["Upload"]
    node1["Index"]
    node2["Retrieve"]
    node3["Generate evidence"]
    node4["Confirm draft"]
    node0 --> node1 --> node2 --> node3 --> node4
```

The planned React client uses a loopback FastAPI API and product-scoped cookie sessions. A PostgreSQL-backed worker owns durable ingestion and query jobs. The database design places common identity, files, jobs and events in [shared core](../shared/core.sql), followed by [domain tables](../schema.sql) for immutable sources, index/model versions, tools and evaluation. Both membership and tenant/version scope must be enforced. The optional local CPU model proposes drafts through bounded tools. An authorized editor confirms the exact payload in a separate request.

The [UI contract](../UI_SPEC.md), [domain API](../API.yaml), [shared API](../shared/COMMON_API.yaml) and [evaluation contract](../ML_EVALUATION.md) describe the remaining implementation. The evaluation plan separates fixtures from measured model runs and requires human-reviewed questions and a one-time final holdout.
