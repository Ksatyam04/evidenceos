"""EvidenceOS native diagnostics and foundation commands."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
DB_HOST = "127.0.0.1"
DB_PORT = 5433
DB_NAME = "evidenceos_dev"
DB_SETTINGS = ("MIGRATION_DATABASE_URL", "DATABASE_URL")
API_PORT = 8104

WINDOWS_INVENTORY = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor
$gpus = Get-CimInstance Win32_VideoController
$disk = Get-PSDrive -Name ([IO.Path]::GetPathRoot((Get-Location).Path).Substring(0, 1))
$listeners = @(Get-NetTCPConnection -State Listen |
    Where-Object { $_.LocalPort -in @(5104, 8104, 8080, 5432, 5433) } |
    Select-Object LocalPort, @{Name='LocalAddress'; Expression={
        if ($_.LocalAddress -in @('0.0.0.0', '::', '127.0.0.1', '::1')) { $_.LocalAddress }
        else { 'other interface' }
    }} | Sort-Object LocalPort, LocalAddress -Unique)
[ordered]@{
    os = "$($os.Caption) build $($os.BuildNumber)"
    powershell = $PSVersionTable.PSVersion.ToString()
    cpu = (@($cpu | ForEach-Object { $_.Name.Trim() }) -join ', ')
    physical_cores = ($cpu | Measure-Object NumberOfCores -Sum).Sum
    logical_processors = ($cpu | Measure-Object NumberOfLogicalProcessors -Sum).Sum
    visible_ram_gib = [Math]::Round($os.TotalVisibleMemorySize / 1MB, 2)
    available_ram_gib = [Math]::Round($os.FreePhysicalMemory / 1MB, 2)
    workspace_drive_free_gib = [Math]::Round($disk.Free / 1GB, 2)
    display_adapters = @($gpus | ForEach-Object { $_.Name })
    listeners = $listeners
} | ConvertTo-Json -Depth 4 -Compress
"""

DATABASE_PROBE = """
SELECT current_setting('server_version_num'), inet_server_port(),
       inet_server_addr() = inet '127.0.0.1',
       current_database() = 'evidenceos_dev',
       current_setting('transaction_read_only'),
       r.rolsuper, r.rolbypassrls, r.oid = d.datdba,
       pg_has_role(current_user, d.datdba, 'SET'),
       has_schema_privilege('public', 'USAGE'),
       has_schema_privilege('public', 'CREATE'),
       tables.total, tables.owned, tables.selectable
FROM pg_roles r CROSS JOIN pg_database d
CROSS JOIN LATERAL (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE c.relowner = r.oid) AS owned,
           count(*) FILTER (WHERE has_table_privilege(c.oid, 'SELECT')) AS selectable
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
) tables
WHERE r.rolname = current_user AND d.datname = current_database();
"""
DATABASE_FIELDS = (
    "server_version_num", "server_port", "ipv4_loopback", "expected_database",
    "read_only", "superuser", "bypass_rls", "database_owner",
    "can_set_database_owner_role", "public_schema_usage", "public_schema_create",
    "public_table_count", "public_tables_owned", "public_tables_selectable",
)


class ProbeError(Exception):
    """A diagnostic safe to include in supervisor output."""


def run_probe(argv, *, env=None, timeout=15, input_text=None):
    try:
        return subprocess.run(
            argv,
            cwd=ROOT,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            input=input_text,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ProbeError("probe timed out") from None
    except OSError:
        raise ProbeError("could not launch the executable") from None


def tool_version(command, version_pattern):
    path = shutil.which(command)
    if path is None:
        raise ProbeError("executable unavailable on PATH")
    result = run_probe([path, "--version"])
    if result.returncode != 0:
        raise ProbeError(f"version probe exited {result.returncode}")
    match = re.fullmatch(version_pattern, result.stdout.strip())
    if match is None:
        raise ProbeError("unexpected version output")
    return match[1]


def windows_inventory():
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        raise ProbeError("powershell.exe unavailable on PATH")
    result = run_probe(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", WINDOWS_INVENTORY],
        timeout=30,
    )
    if result.returncode != 0:
        if "access denied" in result.stderr.lower():
            raise ProbeError("Windows denied access to inventory metadata")
        raise ProbeError(f"Windows inventory exited {result.returncode}")
    try:
        return json.loads(result.stdout.lstrip("\ufeff"))
    except ValueError:
        raise ProbeError("Windows inventory returned invalid JSON") from None


def loopback_bind(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((DB_HOST, port))
        except OSError as exc:
            return f"bind failed (Windows error {exc.winerror})"
    return "exclusive loopback bind succeeded"


def database_settings(names=DB_SETTINGS):
    try:
        lines = (ROOT / ".env.local").read_text(encoding="utf-8-sig").splitlines()
    except PermissionError:
        raise ProbeError("access denied reading project .env.local") from None
    except (OSError, UnicodeError):
        raise ProbeError("project .env.local is missing or unreadable") from None
    values = {}
    for line in lines:
        name, sep, value = line.partition("=")
        name = name.strip()
        if sep and name in names:
            if name in values:
                raise ProbeError(f"duplicate {name} in .env.local")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[name] = value
    return values


def database_connection(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme not in {"postgres", "postgresql"}
            or (url.hostname, url.port, url.path) != (DB_HOST, DB_PORT, f"/{DB_NAME}")
            or url.query or url.fragment or not url.username or not url.password
        ):
            raise ValueError
        username, password = unquote(url.username), unquote(url.password)
        if "\x00" in username or "\x00" in password:
            raise ValueError
    except ValueError:
        raise ProbeError(
            "expected a credentialed local URI for 127.0.0.1:5433/evidenceos_dev without URI options"
        ) from None
    return {
        "PGHOST": DB_HOST,
        "PGPORT": str(DB_PORT),
        "PGDATABASE": DB_NAME,
        "PGUSER": username,
        "PGPASSWORD": password,
        "PGCONNECT_TIMEOUT": "3",
        "PGOPTIONS": "-c default_transaction_read_only=on",
    }


def database_status(psql, connection):
    # Credentials are scoped to the child environment. Never emit either raw stream.
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PG")}
    env.update(connection)
    result = run_probe(
        [psql, "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-c", DATABASE_PROBE],
        env=env,
        timeout=8,
    )
    if result.returncode != 0:
        message = result.stderr.lower()
        if "password authentication failed" in message:
            detail = "authentication failed"
        elif "connection refused" in message:
            detail = "server refused the connection"
        elif "timeout expired" in message:
            detail = "connection timed out"
        else:
            detail = "connection or catalog query failed"
        raise ProbeError(f"{detail} (psql exit {result.returncode})")
    row = result.stdout.strip()
    if re.fullmatch(r"\d+\|\d+\|[tf]\|[tf]\|on(?:\|[tf]){6}(?:\|\d+){3}", row) is None:
        raise ProbeError("unexpected read-only catalog response")
    return dict(zip(DATABASE_FIELDS, row.split("|"), strict=True))


def inventory_database():
    psql = shutil.which("psql.exe")
    if psql is None:
        raise ProbeError("configured psql.exe unavailable on PATH")
    values = database_settings()
    statuses, failures, connections = {}, [], {}
    for key in DB_SETTINGS:
        try:
            connection = database_connection(values.get(key, ""))
            connections[key] = connection["PGUSER"]
            status = database_status(psql, connection)
            statuses[key] = status
            if (
                int(status["server_version_num"]) // 10000 != 17
                or status["server_port"] != str(DB_PORT)
                or status["ipv4_loopback"] != "t"
                or status["expected_database"] != "t"
                or status["public_schema_usage"] != "t"
            ):
                failures.append(f"{key}: PostgreSQL 17 loopback/database/schema prerequisites failed")
            if key == "MIGRATION_DATABASE_URL" and status["public_schema_create"] != "t":
                failures.append(f"{key}: configured role lacks CREATE on public")
            if key == "DATABASE_URL":
                elevated = ("superuser", "bypass_rls", "database_owner",
                            "can_set_database_owner_role", "public_schema_create")
                if any(status[field] == "t" for field in elevated) or status["public_tables_owned"] != "0":
                    failures.append(f"{key}: configured runtime role has owner or elevated privileges")
        except ProbeError as exc:
            failures.append(f"{key}: {exc}")
    if len(connections) == 2 and len(set(connections.values())) != 2:
        failures.append("migration and runtime must use different PostgreSQL roles")
    return statuses, failures


def runtime_database():
    """Check the service using only the configured non-owner runtime identity."""
    psql = shutil.which("psql.exe" if sys.platform == "win32" else "psql")
    if psql is None:
        raise ProbeError("configured psql unavailable on PATH")
    connection = database_connection(database_settings().get("DATABASE_URL", ""))
    status = database_status(psql, connection)
    elevated = (
        "superuser", "bypass_rls", "database_owner", "can_set_database_owner_role",
        "public_schema_create",
    )
    if (
        int(status["server_version_num"]) // 10000 != 17
        or status["server_port"] != str(DB_PORT)
        or status["ipv4_loopback"] != "t"
        or status["expected_database"] != "t"
        or status["public_schema_usage"] != "t"
        or status["public_tables_owned"] != "0"
        or any(status[field] == "t" for field in elevated)
    ):
        raise ProbeError("PostgreSQL 17 runtime identity or target failed prerequisite checks")
    return status


def doctor():
    if sys.platform != "win32":
        print("Doctor requires the native Windows environment.", file=sys.stderr)
        return 1

    failures = []
    tools = {}
    for name, command, pattern in (
        ("python", "python.exe", r"Python (3\.12\.\d+)"),
        ("node", "node.exe", r"v(24\.\d+\.\d+)"),
        ("npm", "npm.cmd", r"(\d+\.\d+\.\d+)"),
        ("git", "git.exe", r"git version ([0-9A-Za-z.]+)"),
        ("psql", "psql.exe", r"psql \(PostgreSQL\) (17\.\d+)"),
    ):
        try:
            tools[name] = tool_version(command, pattern)
        except ProbeError as exc:
            failures.append(f"{name}: {exc}")

    hardware, database, ports, warnings = {}, {}, {}, []
    try:
        hardware = windows_inventory()
    except ProbeError as exc:
        failures.append(str(exc))
    if any(
        listener["LocalPort"] == DB_PORT and listener["LocalAddress"] in {"0.0.0.0", "::"}
        for listener in hardware.get("listeners", [])
    ):
        warnings.append("Existing PostgreSQL listens on wildcard addresses. Keep the application connection on loopback.")
    for name, port in (("web", 5104), ("api", 8104), ("optional_model", 8080)):
        result = loopback_bind(port)
        ports[str(port)] = result
        if result.startswith("bind failed"):
            (warnings if name == "optional_model" else failures).append(f"{name} {port}: {result}")

    try:
        database, db_failures = inventory_database()
        failures.extend(db_failures)
    except ProbeError as exc:
        failures.append(str(exc))

    print(json.dumps({
        "check": "E00 native Windows inventory",
        "tools": tools,
        "hardware": hardware,
        "exclusive_loopback_binds": ports,
        "database": database,
        "llama_cpp_on_path": {
            name: shutil.which(f"{name}.exe") is not None
            for name in ("llama-server", "llama-cli")
        },
        "setup": "Existing native tools and PostgreSQL only. Local CPU trial belongs to E08.",
        "warnings": warnings,
        "failures": failures,
    }, indent=2))
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = {
        "doctor": "Check native runtimes, ports and the configured database roles",
        "seed": "Stage the checked-in synthetic fixture job",
        "worker": "Process durable document ingestion and index build jobs",
        "fixture-worker": "Process the staged synthetic fixture job once",
        "serve": "Serve the EvidenceOS API on 127.0.0.1:8104",
        "provision-local": "Create a local account and its own workspace (interactive)",
        "smoke": "Run isolated fixture processing and live API/DB checks",
        "test": "Run the backend fixture and HTTP contract tests",
        "verify": "Run backend, smoke, frontend and browser checks with a manifest",
        "migrate": "Apply versioned migrations to the existing development baseline",
        "test-migrations": "Verify fresh PostgreSQL migrations and runtime authorization in a disposable schema",
        "model-trial": "Measure the pinned Qwen CPU candidate with synthetic prompts",
        "generation-check": "Verify real local generation and draft confirmation in a disposable PostgreSQL schema",
    }
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command, help_text in commands.items():
        subparser = subparsers.add_parser(command, help=help_text)
        if command == "model-trial":
            subparser.add_argument("--no-mmap", action="store_true", help="Load model tensors without memory mapping")
            subparser.add_argument("--grounded", action="store_true", help="Check short structured citations on synthetic sources")
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor()
    if args.command == "model-trial":
        from scripts.model_trial import run

        return run(no_mmap=args.no_mmap, grounded=args.grounded)

    if args.command in {"migrate", "test-migrations"}:
        from scripts.database import run

        return run(args.command)

    from scripts.foundation import run

    return run(args.command)


if __name__ == "__main__":
    sys.exit(main())
