"""Measure the pinned Windows CPU model with a fixed synthetic workload."""

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
import platform
import re
import secrets
import shutil
import subprocess
from threading import Event, Thread
import time
from uuid import uuid4
from zipfile import ZipFile

from scripts.project import ROOT, loopback_bind


CACHE = ROOT / ".cache" / "model-trial"
MODEL = {
    "name": "Qwen3-1.7B-Q8_0.gguf",
    "revision": "90862c4b9d2787eaed51d12237eafdfe7c5f6077",
    "expected_sha256": "061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a",
    "bytes": 1834426016,
    "quantization": "Q8_0",
    "license": "Apache-2.0",
}
RUNTIME = {
    "name": "llama-b6500-bin-win-cpu-x64.zip",
    "revision": "a7a98e0fffed794396b3fbad4dcdbbc184963645",
    "expected_sha256": "73e00267e852e666a6fce2c3fb7a2603dd1934a37259f3f45c2c1b6983fa605a",
    "bytes": 13992302,
    "license": "MIT",
}
PORT = 8080
CONTEXT = 2048
MAX_TOKENS = 16
MIB = 2**20
MIN_AVAILABLE = 256 * MIB
MAX_WORKING_SET = 2560 * MIB
STARTUP_SECONDS = 60
REQUEST_SECONDS = 25
TOTAL_SECONDS = 240
FLAGS = [
    "--host", "127.0.0.1", "--port", str(PORT),
    "--ctx-size", str(CONTEXT), "--parallel", "1",
    "--threads", "4", "--threads-batch", "4", "--batch-size", "128", "--ubatch-size", "128",
    "--n-gpu-layers", "0", "--no-warmup", "--no-context-shift", "--no-webui", "--jinja",
]
REQUEST = {
    "temperature": 0, "seed": 42, "max_tokens": MAX_TOKENS,
    "cache_prompt": False, "stream": False, "chat_template_kwargs": {"enable_thinking": False},
}
SYSTEM = "Answer with one word copied from the evidence. If it is missing, reply UNKNOWN."
PROBES = [
    ("The Atlas relay is painted amber.", "What color is the Atlas relay?", "amber"),
    ("The handoff queue belongs to Lina.", "Who owns the handoff queue?", "Lina"),
    ("The default export format is CSV.", "What is the default export format?", "CSV"),
    ("The West sensor uses a ceramic cover.", "What material covers the West sensor?", "ceramic"),
    ("In v2 the alert channel is email. In v3 it is chat.", "What is the v3 alert channel?", "chat"),
    ("The North route ends at Harbor.", "Where does the North route end?", "Harbor"),
    ("The staging key is maple. The demo key is cedar.", "What is the demo key?", "cedar"),
    ("The backup job starts on Sunday.", "What day does the backup job start?", "Sunday"),
    ("The Lumen release has two documentation pages.", "Who approved the Lumen release?", "UNKNOWN"),
    ("The East relay is painted blue.", "What color is the South relay?", "UNKNOWN"),
]


class TrialError(Exception):
    pass


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (field, ctypes.c_uint64) for field in (
            "total", "available", "commit_limit", "commit_available",
            "virtual_total", "virtual_available", "virtual_extended",
        )
    ]


class ProcessMemory(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
        (field, ctypes.c_size_t) for field in (
            "peak_working_set", "working_set", "peak_paged_pool", "paged_pool",
            "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile",
        )
    ]


def memory_status():
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise TrialError("Windows physical memory measurement failed")
    return status


def cpu_name():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    except OSError:
        return platform.processor()


def monitor(process, stop, metrics, *, total_seconds=TOTAL_SECONDS):
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    read_memory = kernel.K32GetProcessMemoryInfo
    read_memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD)
    handle = kernel.OpenProcess(0x0410, False, process.pid)  # query information and VM read
    below_floor = 0
    started = time.monotonic()
    try:
        if not handle and process.poll() is None:
            raise TrialError("Windows denied access to llama-server memory counters")
        while handle and process.poll() is None:
            counters = ProcessMemory()
            counters.size = ctypes.sizeof(counters)
            if not read_memory(handle, ctypes.byref(counters), counters.size):
                if process.poll() is not None:
                    return
                raise TrialError("Windows process memory measurement failed")
            available = memory_status().available
            metrics["samples"] += 1
            metrics["min_available_physical_bytes"] = min(metrics["min_available_physical_bytes"], available)
            metrics["peak_process_working_set_bytes"] = counters.peak_working_set
            below_floor = below_floor + 1 if available < MIN_AVAILABLE else 0
            if below_floor >= 4:
                raise TrialError("Available physical memory remained below the trial floor")
            if counters.peak_working_set > MAX_WORKING_SET:
                raise TrialError("llama-server exceeded the working-set ceiling")
            if total_seconds is not None and time.monotonic() - started > total_seconds:
                raise TrialError("llama-server exceeded the total trial deadline")
            if stop.wait(0.2):
                return
    except (OSError, TrialError) as exc:
        metrics["stop_reason"] = str(exc)
        if process.poll() is None:
            process.kill()
    finally:
        if handle:
            kernel.CloseHandle(handle)


def verify_artifact(artifact):
    path = CACHE / artifact["name"]
    if not path.is_file():
        raise TrialError(f"Missing pinned local artifact {artifact['name']}")
    if path.stat().st_size != artifact["bytes"]:
        raise TrialError(f"Size mismatch for {artifact['name']}")
    with path.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != artifact["expected_sha256"]:
        raise TrialError(f"SHA-256 mismatch for {artifact['name']}")
    return path, actual


def request_json(key, path, timeout, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        connection.request(
            "POST" if payload is not None else "GET", path,
            body=json.dumps(payload) if payload is not None else None,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        with connection.getresponse() as response:
            body = response.read(64 * 1024 + 1)
            if len(body) > 64 * 1024:
                raise TrialError("llama-server response exceeded the byte ceiling")
            return response.status, json.loads(body) if response.status == 200 else None
    finally:
        connection.close()


def wait_ready(process, key, started):
    while time.monotonic() - started < STARTUP_SECONDS:
        if process.poll() is not None:
            raise TrialError("llama-server exited before readiness")
        try:
            status, health = request_json(key, "/health", 1)
            if status == 200 and health == {"status": "ok"}:
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    raise TrialError("llama-server exceeded the startup deadline")


def completion_metrics(response, expected):
    try:
        choice, = response["choices"]
        content = choice["message"]["content"]
        usage = response["usage"]
        tokens = usage["completion_tokens"]
        prompt_tokens = usage["prompt_tokens"]
        timings = response["timings"]
        prompt_ms = timings["prompt_ms"]
        decode_ms = timings["predicted_ms"]
        if (type(tokens) is not int or type(prompt_tokens) is not int
                or not 0 < tokens <= MAX_TOKENS or not 0 < prompt_tokens <= CONTEXT - tokens
                or timings["cache_n"] != 0 or timings["predicted_n"] != tokens
                or choice["finish_reason"] not in {"stop", "length"}):
            raise ValueError
        if not all(type(value) in (int, float) and math.isfinite(value) and value > 0
                   for value in (prompt_ms, decode_ms)):
            raise ValueError
        content = content.strip()
        if not content:
            raise ValueError
        valid = re.fullmatch(r"[a-zA-Z]+", content) is not None
        return {
            "prompt_tokens": prompt_tokens,
            "generated_tokens": tokens,
            "prompt_ms": prompt_ms,
            "decode_ms": decode_ms,
            "finish_reason": choice["finish_reason"],
            "valid_one_word": valid,
            "matches_expected": valid and content.casefold() == expected.casefold(),
            "expected_abstention": expected == "UNKNOWN",
        }
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        raise TrialError("llama-server response lacked valid bounded generation metrics") from None


def complete_baseline(report, key, started):
    for index, (evidence, question, expected) in enumerate(PROBES, 1):
        messages = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Evidence: {evidence}\nQuestion: {question}"},
        ]
        request_started = time.monotonic()
        if index == 1:
            report["first_request_started_ms_since_launch"] = milliseconds(started)
        try:
            code, response = request_json(key, "/v1/chat/completions", REQUEST_SECONDS, {
                **REQUEST, "messages": messages,
            })
        except TimeoutError:
            report["interrupted_probe"] = {"id": index, "wall_ms": milliseconds(request_started)}
            raise TrialError(f"Completion {index} exceeded the {REQUEST_SECONDS}-second deadline") from None
        elapsed = milliseconds(request_started)
        if code != 200 or elapsed > REQUEST_SECONDS * 1000:
            raise TrialError(f"Completion {index} failed its response or time limit (HTTP {code})")
        report["probes"].append({
            "id": index, "phase": "cold_process" if index == 1 else "warm_process",
            "wall_ms": elapsed, **completion_metrics(response, expected),
        })


def measure(report, directory, executable, model_path, complete):
    if loopback_bind(PORT) != "exclusive loopback bind succeeded":
        raise TrialError(f"Trial port {PORT} is unavailable")
    status = memory_status()
    report["hardware"]["available_before_launch_bytes"] = status.available
    if status.available < MIN_AVAILABLE:
        raise TrialError("Available physical memory is below the trial floor")

    metrics = {
        "samples": 0,
        "min_available_physical_bytes": status.available,
        "peak_process_working_set_bytes": 0,
    }
    report["memory"] = metrics
    key = secrets.token_hex(32)
    command = [str(executable), "-m", str(model_path), "--api-key", key, *report["configuration"]["flags"]]
    env = {"SystemRoot": os.environ["SystemRoot"], "TEMP": str(directory), "TMP": str(directory)}
    with (directory / "server.log").open("wb") as log:
        started = time.monotonic()
        process = subprocess.Popen(
            command, cwd=executable.parent, env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        stop = Event()
        watchdog = Thread(target=monitor, args=(process, stop, metrics), daemon=True)
        watchdog.start()
        try:
            wait_ready(process, key, started)
            report["startup_ms"] = milliseconds(started)
            code, props = request_json(key, "/props", 3)
            if code != 200 or props["default_generation_settings"]["n_ctx"] != CONTEXT:
                raise TrialError("llama-server did not report the pinned context")
            template = props["chat_template"]
            if not isinstance(template, str) or "enable_thinking" not in template:
                raise TrialError("llama-server did not report the embedded Qwen template")
            report["model"]["chat_template_sha256"] = hashlib.sha256(template.encode("utf-8")).hexdigest()
            complete(report, key, started)
        except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError) as exc:
            raise TrialError(f"llama-server request or response failed ({type(exc).__name__})") from None
        finally:
            stop.set()
            watchdog.join()
            report["runtime"]["exited_during_trial"] = process.poll()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            report["runtime"]["elapsed_ms"] = milliseconds(started)
            if metrics.get("stop_reason"):
                raise TrialError(metrics["stop_reason"])
    if metrics["peak_process_working_set_bytes"] <= 0:
        raise TrialError("No llama-server working-set measurement was collected")


def milliseconds(started):
    return round((time.monotonic() - started) * 1000, 1)


def run_trial(report, directory, complete):
    if platform.system() != "Windows" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise TrialError("The pinned runtime requires x64 Windows")
    status = memory_status()
    report["hardware"].update({
        "processor": cpu_name(),
        "physical_ram_bytes": status.total,
        "available_at_preflight_bytes": status.available,
    })
    model_path, report["model"]["verified_sha256"] = verify_artifact(MODEL)
    archive, report["runtime"]["verified_sha256"] = verify_artifact(RUNTIME)
    report["model"]["tokenizer_revision"] = "embedded GGUF tokenizer pinned by verified model SHA-256"
    binary_dir = directory / "runtime"
    with ZipFile(archive) as package:
        package.extractall(binary_dir)  # only the exact SHA-256-verified official archive
    executable = binary_dir / "llama-server.exe"
    with executable.open("rb") as source:
        report["runtime"]["executable_sha256"] = hashlib.file_digest(source, "sha256").hexdigest()
    version = subprocess.run(
        [str(executable), "--version"], cwd=binary_dir, capture_output=True, timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW, check=False,
    )
    version_output = version.stdout + version.stderr
    build = re.search(rb"version: 6500 \(a7a98e0f\)", version_output)
    backend = re.search(rb"loaded CPU backend from [^\r\n]*(ggml-cpu-[a-z0-9]+\.dll)", version_output)
    if version.returncode or not build or not backend:
        raise TrialError(f"Pinned llama-server did not report build 6500 (exit {version.returncode})")
    report["runtime"]["observed_build"] = "6500 (a7a98e0f)"
    report["runtime"]["cpu_backend"] = backend.group(1).decode("ascii")
    measure(report, directory, executable, model_path, complete)


def run(*, no_mmap=False, grounded=False):
    complete, system, probes, request = complete_baseline, SYSTEM, PROBES, REQUEST
    if grounded:
        from scripts import grounded_trial

        complete, system = grounded_trial.complete, grounded_trial.SYSTEM
        probes, request = grounded_trial.PROBES, grounded_trial.CONFIG
    started_at = datetime.now(timezone.utc)
    directory = CACHE / f"{started_at:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    directory.mkdir(parents=True)
    report = {
        "task": "E09" if grounded else "E08", "status": "blocked", "mode": "local_model_hardware_trial",
        "scope": "synthetic feasibility probes; no reviewed gold or final holdout data",
        "started_at_utc": started_at.isoformat(timespec="seconds"),
        "model": MODEL.copy(), "runtime": RUNTIME.copy(),
        "hardware": {
            "os": platform.system(), "os_version": platform.version(),
            "architecture": platform.machine(),
            "logical_cpus": os.cpu_count(),
            "project_disk_free_bytes": shutil.disk_usage(ROOT).free,
        },
        "configuration": {
            "flags": [*FLAGS, "--no-mmap"] if no_mmap else FLAGS,
            "memory_mapping": not no_mmap, "request_settings": request, "probe_count": len(probes),
            "prompt_set_revision": "synthetic-e09-grounded-v1" if grounded else "synthetic-e08-v1",
            "prompt_set_sha256": hashlib.sha256(json.dumps([system, probes]).encode()).hexdigest(),
            "min_available_physical_bytes": MIN_AVAILABLE, "max_working_set_bytes": MAX_WORKING_SET,
            "startup_limit_seconds": STARTUP_SECONDS, "request_limit_seconds": REQUEST_SECONDS,
            "process_limit_seconds": TOTAL_SECONDS,
            "cold_definition": "new process, startup warmup disabled, OS file cache uncontrolled",
        },
        "probes": [],
    }
    try:
        run_trial(report, directory, complete)
        report["status"] = "measured"
    except TrialError as exc:
        report["blocker"] = str(exc)
    except (OSError, subprocess.TimeoutExpired) as exc:
        report["blocker"] = f"Local artifact or process operation failed ({type(exc).__name__})"
    except KeyboardInterrupt:
        report["blocker"] = "Trial interrupted"
    finally:
        report_path = directory / "report.json"
        temporary = report_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(report_path)
    print(f"{report['task']} {report['status']}: {report_path.relative_to(ROOT)}")
    if report["status"] == "blocked":
        print(report["blocker"])
        return 1
    return 0
