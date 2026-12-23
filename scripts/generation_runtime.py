"""Launch the verified Windows model artifacts for the local API."""

from contextlib import contextmanager
import hashlib
import http.client
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from zipfile import ZipFile

from backend.app.generation import Generation
from backend.app.grounded_output import MAX_OUTPUT_LENGTH
from backend.app.notes import NoteKeys
from backend.app.workspace import WorkspaceError
from scripts.model_trial import (
    CACHE, CONTEXT, FLAGS, MIN_AVAILABLE, MODEL, PORT, REQUEST, RUNTIME,
    TrialError, memory_status, monitor, request_json, verify_artifact, wait_ready,
)
from scripts.project import ProbeError, loopback_bind

TEMPLATE_SHA = "57f1fd00f0013a2be96aa79b857391f27e23df5b5f847072b524c897e24d0361"
OUTPUT_TOKENS = 64
REQUEST_SECONDS = 45


def pinned_completion(key, messages, schema, memory):
    started = time.monotonic()
    try:
        status, response = request_json(key, "/v1/chat/completions", REQUEST_SECONDS, {
            **REQUEST, "max_tokens": OUTPUT_TOKENS, "messages": messages,
            "response_format": {"type": "json_object", "schema": schema},
        })
        if status != 200:
            raise TrialError(f"Local inference returned HTTP {status}.")
        if (time.monotonic() - started) > REQUEST_SECONDS:
            raise TrialError("Local inference exceeded its request deadline.")
        choice, = response["choices"]
        usage = response["usage"]
        if not (0 < usage["prompt_tokens"] < CONTEXT - OUTPUT_TOKENS
                and 0 < usage["completion_tokens"] <= OUTPUT_TOKENS
                and response["timings"]["cache_n"] == 0):
            raise TrialError("Local inference returned out-of-budget token counts or reused context.")
        raw = choice["message"]["content"]
        if choice["finish_reason"] != "stop" or not isinstance(raw, str) or len(raw) > MAX_OUTPUT_LENGTH:
            raw = ""  # Count the response and let the shared malformed-output budget handle it.
        return raw, {"prompt_tokens": usage["prompt_tokens"], "generated_tokens": usage["completion_tokens"],
                     "wall_ms": round((time.monotonic() - started) * 1000)}
    except (OSError, ValueError, KeyError, TypeError, TrialError, http.client.HTTPException) as exc:
        if "stop_reason" in memory:
            detail = "The local generation watchdog stopped the runtime under its resource limits."
        elif isinstance(exc, TrialError):
            detail = str(exc)
        elif isinstance(exc, TimeoutError):
            detail = "Local inference exceeded its request deadline."
        else:
            detail = "The bounded local model request could not complete."
        raise WorkspaceError(503, "model_unavailable", detail) from None


@contextmanager
def runtime_directory():
    directory = TemporaryDirectory(prefix="product-", dir=CACHE)
    try:
        yield Path(directory.name)
    finally:
        for delay in (0, 0.25, 1):
            time.sleep(delay)
            try:
                directory.cleanup()
                break
            except PermissionError:
                continue
        else:
            print("The pinned runtime exited. Windows still has a lock on its private extraction directory.",
                  file=sys.stderr)


@contextmanager
def local_generation():
    if os.name != "nt":
        raise ProbeError("Generation requires the pinned Windows CPU runtime")
    try:
        available = memory_status().available
        if available < MIN_AVAILABLE or loopback_bind(PORT) != "exclusive loopback bind succeeded":
            raise TrialError("Generation requires the RAM floor and a free loopback port 8080")
        model_path, model_sha = verify_artifact(MODEL)
        archive, _ = verify_artifact(RUNTIME)
        with runtime_directory() as directory:
            with ZipFile(archive) as package:
                package.extractall(directory)  # Exact pinned archive was verified above.
            binary = directory / "llama-server.exe"
            with binary.open("rb") as source:
                binary_sha = hashlib.file_digest(source, "sha256").hexdigest()
            key = secrets.token_hex(32)
            env = {"SystemRoot": os.environ["SystemRoot"], "TEMP": str(directory), "TMP": str(directory)}
            process = subprocess.Popen(
                [str(binary), "-m", str(model_path), "--api-key", key, *FLAGS], cwd=directory, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            stop = Event()
            memory = {"samples": 0, "min_available_physical_bytes": available, "peak_process_working_set_bytes": 0}
            watchdog = Thread(target=monitor, args=(process, stop, memory), kwargs={"total_seconds": None},
                              daemon=True)
            watchdog.start()
            try:
                wait_ready(process, key, time.monotonic())
                status, props = request_json(key, "/props", 3)
                if status != 200 or props["default_generation_settings"]["n_ctx"] != CONTEXT:
                    raise TrialError("Generation context mismatch")
                if hashlib.sha256(props["chat_template"].encode("utf-8")).hexdigest() != TEMPLATE_SHA:
                    raise TrialError("Generation chat template mismatch")
                provenance = {
                    "name": MODEL["name"], "revision": MODEL["revision"], "file_sha256": model_sha,
                    "tokenizer_revision": model_sha, "chat_template_sha256": TEMPLATE_SHA,
                    "runtime_revision": RUNTIME["revision"], "runtime_executable_sha256": binary_sha,
                    "quantization": MODEL["quantization"], "license": MODEL["license"],
                    "source_url": f'https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/blob/{MODEL["revision"]}/{MODEL["name"]}',
                    "context_tokens": CONTEXT, "max_output_tokens": OUTPUT_TOKENS, "seed": REQUEST["seed"],
                    "temperature": REQUEST["temperature"], "runtime_flags": FLAGS, "cache_prompt": False,
                    "request_limit_seconds": REQUEST_SECONDS,
                }
                yield Generation(lambda messages, schema: pinned_completion(key, messages, schema, memory), provenance)
            finally:
                stop.set()
                watchdog.join()
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
    except (TrialError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        reason = str(exc) if isinstance(exc, TrialError) else type(exc).__name__
        raise ProbeError(f"Pinned local generation unavailable ({reason})") from None


def configured_note_keys(settings):
    import json

    try:
        active = settings["EVIDENCEOS_NOTE_ACTIVE_KEY"]
        keys = {name: bytes.fromhex(value) for name, value in json.loads(settings["EVIDENCEOS_NOTE_KEYS"]).items()}
        return NoteKeys(active, keys)
    except (AttributeError, KeyError, ValueError, TypeError):
        raise ProbeError("Configure valid versioned note signing keys in .env.local") from None
