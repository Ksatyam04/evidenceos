# EvidenceOS

EvidenceOS is a planned local workspace for evidence retrieval and controlled AI workflows with auditable provenance.

## Status

E00 provides a native Windows prerequisite check. The API, worker, web UI, retrieval and generation are specified in the contracts and await implementation.

The reference implementation is AI-assisted. Evaluation results will be recorded after their checks run.

From the project directory in PowerShell, run the check with the installed Python:

~~~powershell
& (Get-Command python.exe).Source -m scripts.project doctor
~~~

The check inventories runtimes, hardware and ports, then connects in read-only mode to the existing PostgreSQL 17 service at 127.0.0.1:5433 using both roles from the private project configuration. See the Windows setup notes for the observed database grants and listener configuration.

## Project documentation

- [Architecture](docs/architecture.md)
- [Native Windows setup and E00 inventory](docs/windows-setup.md)
- [Product specification](SPEC.md)
- [Acceptance criteria](ACCEPTANCE.md)
- [Latest verification](docs/test-results.md)
