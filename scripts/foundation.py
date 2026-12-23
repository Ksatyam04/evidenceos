"""Run and verify the executable E01 foundation."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

from backend.app import fixtures
from scripts.project import API_PORT, DB_HOST, ROOT, ProbeError, database_settings, runtime_database


SOURCE = ROOT / "data" / "fixtures" / "foundation.json"
CACHE = ROOT / ".cache"
DEFAULT_FIXTURES = CACHE / "foundation"
FIXTURE_MODE = "synthetic_fixture"


def seed(directory=DEFAULT_FIXTURES):
    digest = fixtures.seed(SOURCE, directory)
    print(f"Staged synthetic fixture job ({digest}).")


def fixture_worker(directory=DEFAULT_FIXTURES):
    count = fixtures.process(SOURCE, directory)
    print(f"Verified {count} synthetic fixture cases.")


def worker():
    from scripts.database import local_worker_key

    runtime_database()
    print("Processing EvidenceOS ingestion and index jobs. Press Ctrl+C to stop.", flush=True)
    process_jobs("public", local_worker_key())


def process_jobs(schema, key):
    from backend.app.index_worker import IndexWorker
    from backend.app.ingestion_worker import IngestionWorker

    ingestion, indexing = IngestionWorker(schema, key), IndexWorker(schema, key)
    while True:
        ingested = ingestion.run_once()
        indexed = indexing.run_once()
        if not ingested and not indexed:
            time.sleep(1)


def listener(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((DB_HOST, port))
    except OSError:
        sock.close()
        raise ProbeError(f"cannot bind API to {DB_HOST}:{port}") from None
    return sock


def api_server(**workspace_options):
    from uvicorn import Config, Server

    from backend.app.main import create_app

    return Server(Config(create_app(**workspace_options), log_level="warning", access_log=False))


def serve():
    runtime_database()
    settings = database_settings(("EVIDENCEOS_ENABLE_GENERATION", "EVIDENCEOS_NOTE_ACTIVE_KEY",
                                  "EVIDENCEOS_NOTE_KEYS"))
    with ExitStack() as stack:
        options = {}
        if "EVIDENCEOS_NOTE_KEYS" in settings or settings.get("EVIDENCEOS_ENABLE_GENERATION") == "1":
            from scripts.generation_runtime import configured_note_keys, local_generation

            options["note_keys"] = configured_note_keys(settings)
            if settings.get("EVIDENCEOS_ENABLE_GENERATION") == "1":
                options["generation"] = stack.enter_context(local_generation())
        server = api_server(**options)
        sock = stack.enter_context(listener(API_PORT))
        print(f"Serving the EvidenceOS API at http://{DB_HOST}:{API_PORT}.", flush=True)
        server.run(sockets=[sock])
        if not server.started:
            raise ProbeError("API did not start")


@contextmanager
def live_api(**workspace_options):
    server = api_server(**workspace_options)
    with listener(0) as sock:
        port = sock.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise ProbeError("verification API did not start")
                time.sleep(0.025)
            yield port
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise ProbeError("verification API did not stop")


@contextmanager
def live_ingestion_worker(db, schema, *, restored_key=None):
    key = restored_key or token_urlsafe(32)
    if restored_key is None:
        db.provision_ingestion_worker(schema, key)
    command = ("import os, sys; from scripts.foundation import process_jobs; "
               "process_jobs(sys.argv[1], os.environ.pop('EVIDENCEOS_TEST_WORKER_KEY'))")
    with subprocess.Popen([sys.executable, "-c", command, schema], cwd=ROOT,
                          env=dict(os.environ, EVIDENCEOS_TEST_WORKER_KEY=key),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        try:
            yield key
            if child.poll() is not None:
                raise ProbeError("verification worker exited")
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=10)


def check_health(port, endpoint):
    # Never use workstation HTTP proxy settings for the loopback check.
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(f"http://{DB_HOST}:{port}/health/{endpoint}", timeout=12) as response:
            if (
                response.status == 200
                and response.headers.get("Cache-Control") == "no-store"
                and json.load(response) == {"status": "ok"}
            ):
                return
    except HTTPError as exc:
        raise ProbeError(f"API {endpoint} returned HTTP {exc.code}") from None
    except (URLError, ValueError, TimeoutError):
        raise ProbeError(f"API {endpoint} response unavailable or invalid") from None
    raise ProbeError(f"API {endpoint} response did not match the foundation contract")


def smoke():
    from scripts.database import Database, test_migrations
    from scripts.evaluation_checks import test_evaluation_registry
    from scripts.ingestion_checks import test_ingestion
    from scripts.retrieval_checks import test_retrieval
    from scripts.workspace_checks import check_workspace_http, workspace_fixture

    CACHE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="smoke-", dir=CACHE) as path:
        directory = Path(path)
        seed(directory)
        fixture_worker(directory)
        report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
        if report.get("passed") is not True or report.get("mode") != FIXTURE_MODE:
            raise ProbeError("worker did not produce a passing synthetic report")
        status = runtime_database()
        with live_api() as port:
            check_health(port, "live")
            check_health(port, "ready")
    print(
        "Live and ready HTTP checks passed using the configured runtime identity "
        f"on PostgreSQL server version {status['server_version_num']}."
    )
    test_migrations(Database())
    origin = "http://127.0.0.1:5104"
    with workspace_fixture() as (db, store, password):
        with live_api(store=store, origin=origin) as port:
            check_workspace_http(port, origin, db, store, password)
    print("E03 HTTP session, CSRF and workspace authorization passed. Disposable schema removed.")
    test_ingestion()
    test_retrieval()
    test_evaluation_registry()


def test():
    # The requested target and method count matter: unittest discovery alone
    # exits zero on an empty suite.
    import unittest

    suite = unittest.defaultTestLoader.discover(str(ROOT / "backend" / "tests"))
    if not suite.countTestCases():
        raise ProbeError("backend test discovery found no tests")
    return int(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_check(checks, name, display, argv, *, env=None, timeout=120):
    started = time.monotonic()
    error = None
    try:
        result = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, timeout=timeout)
        exit_code = result.returncode
        if exit_code and name in {"smoke", "browser"}:
            prefix = {"smoke": "smoke failed (", "browser": "Browser verification failed during "}[name]
            lines = result.stderr.decode("utf-8", errors="replace").splitlines()
            error = next((line for line in lines if line.startswith(prefix)), None)
        if exit_code and error is None:
            error = "command failed; run it directly for details"
    except subprocess.TimeoutExpired:
        exit_code, error = 124, "command timed out"
    except OSError:
        exit_code, error = 1, "could not launch command"
    entry = {
        "name": name, "command": display, "exit_code": exit_code,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }
    if error:
        entry["error"] = error
    checks.append(entry)
    print(f"{name} exited {exit_code}" + (f" ({error})" if error else ""), flush=True)
    return exit_code


def head_commit():
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run([git, "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = result.stdout.strip()
    if result.returncode or len(value) != 40 or any(c not in b"0123456789abcdef" for c in value):
        return None
    return value.decode("ascii")


def verify():
    started = timestamp()
    run_root = CACHE / "verification"
    run_root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=f"{started.replace(':', '')[:15]}-", dir=run_root))
    checks = []
    for name, timeout in (("test", 120), ("smoke", 300)):
        display = f"python -m scripts.project {name}"
        run_check(checks, name, display, [sys.executable, "-m", "scripts.project", name], timeout=timeout)

    npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm")
    npm_env = dict(os.environ, npm_config_cache=str(CACHE / "npm"))
    build_directory = directory / "dist"
    # Vite resolves relative output paths from the frontend root.
    build_argument = (Path("..") / build_directory.relative_to(ROOT)).as_posix()
    frontend_checks = (
        ("frontend-test", ["test"]),
        ("frontend-build", ["run", "build", "--", "--outDir", build_argument]),
    )
    for name, args in frontend_checks:
        display = " ".join(["npm", *args])
        if npm:
            run_check(checks, name, display, [npm, *args], env=npm_env)
        else:
            record_unavailable(checks, name, display, "npm unavailable on PATH")

    browser_command = "npm run test:browser"
    if checks[-1]["exit_code"]:
        record_unavailable(checks, "browser", browser_command, "frontend build did not pass")
    else:
        phase, phase_command = "browser", browser_command
        try:
            from scripts.workspace_checks import workspace_fixture
            # Pick a separate loopback port. Preview will fail if it becomes occupied.
            with listener(0) as sock:
                frontend_port = sock.getsockname()[1]
            origin = f"http://{DB_HOST}:{frontend_port}"
            with workspace_fixture() as (db, store, password):
                with (live_api(store=store, origin=origin) as port,
                      live_ingestion_worker(db, store.schema) as key):
                    temp = str(directory / "browser-temp")
                    Path(temp).mkdir()
                    env = dict(npm_env, EVIDENCEOS_TEST_API_PORT=str(port),
                               EVIDENCEOS_TEST_ORIGIN=origin, EVIDENCEOS_TEST_PASSWORD=password,
                               EVIDENCEOS_BROWSER_ARTIFACT_DIR=str(directory),
                               TMP=temp, TEMP=temp, TMPDIR=temp)
                    run_check(checks, "browser", browser_command, [npm, "run", "test:browser"], env=env, timeout=180)
                if checks[-1]["exit_code"] == 0:
                    from scripts.research_checks import verify_browser_persistence
                    verify_browser_persistence(db, store.schema, directory / "browser.json")
                    phase, phase_command = "restore", "synthetic PostgreSQL restore"
                    from scripts.restore_checks import verify_restore

                    verify_restore(db, store, password, key, origin, directory)
                    checks.append({"name": phase, "command": phase_command, "exit_code": 0})
        except ImportError:
            record_unavailable(checks, phase, phase_command, "API Python dependencies unavailable")
        except ProbeError as exc:
            record_unavailable(checks, phase, phase_command, str(exc))

    manifest = directory / "manifest.json"
    passed = all(check["exit_code"] == 0 for check in checks)
    fixtures.write_json(manifest, {
        "scope": "Foundation, PostgreSQL authorization, workspace navigation, ingestion, retrieval, saved research, passage inspection, evaluation registry and synthetic restore",
        "mode": FIXTURE_MODE,
        "retrieval_model_verified": any(check["name"] == "smoke" and check["exit_code"] == 0 for check in checks),
        "started_at": started,
        "finished_at": timestamp(),
        "head_commit": head_commit(),
        "source": "working tree",
        "python_version": sys.version.split()[0],
        "passed": passed,
        "checks": checks,
        "artifacts": sorted(path.relative_to(ROOT).as_posix() for path in directory.iterdir()
                            if path.is_file() or path == build_directory),
    })
    print(f"Verification manifest written to {manifest.relative_to(ROOT)}.")
    return int(not passed)


def record_unavailable(checks, name, display, reason):
    checks.append({"name": name, "command": display, "exit_code": 1, "error": reason})
    print(f"{name} unavailable ({reason})", file=sys.stderr)


def run(command):
    requires_app = {"serve", "smoke", "test", "verify", "provision-local", "worker", "generation-check"}
    interpreter = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if command in requires_app and sys.prefix == sys.base_prefix and interpreter.is_file():
        try:
            return subprocess.call([str(interpreter), "-m", "scripts.project", command], cwd=ROOT)
        except OSError:
            print("Project Python environment could not start.", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130

    actions = {"seed": seed, "worker": worker, "fixture-worker": fixture_worker,
               "serve": serve, "smoke": smoke, "test": test, "verify": verify}
    try:
        if command == "provision-local":
            from scripts.workspace_accounts import provision_local
            return provision_local() or 0
        if command == "generation-check":
            from scripts.generation_checks import verify as verify_generation

            return verify_generation() or 0
        return actions[command]() or 0
    except (ProbeError, fixtures.FixtureError) as exc:
        print(f"{command} failed ({exc}).", file=sys.stderr)
    except ImportError:
        print(f"{command} failed (Python dependencies unavailable; install backend/requirements.txt).", file=sys.stderr)
    except (OSError, ValueError):
        print(f"{command} failed (required project artifact unavailable or invalid).", file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    return 1
