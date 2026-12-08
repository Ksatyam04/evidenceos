"""Build a private, source-only Windows release candidate from this checkout."""

from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from scripts.project import ROOT, ProbeError, run_probe


ROOT_FILES = {
    "README.md", "ACCEPTANCE.md", "API.yaml", "SPEC.md", "UI_SPEC.md",
    "ML_EVALUATION.md", "schema.sql", "package.json", "package-lock.json",
    "tsconfig.json", "vite.config.ts",
}
SOURCE_TYPES = {
    "backend/app": {".py"},
    "frontend/src": {".css", ".ts", ".tsx"},
    "frontend/tests": {".mjs"},
    "scripts": {".py"},
    "migrations": {".sql"},
}
SUPPORT_FILES = {
    "backend/requirements.txt", "frontend/index.html",
    "backend/tests/fixtures/database/runtime.sql", "backend/tests/fixtures/database/seed.sql",
    "backend/tests/fixtures/documents/guide.html", "backend/tests/fixtures/documents/guide.md",
    "backend/tests/fixtures/documents/guide.txt", "backend/tests/fixtures/documents/untrusted.html",
    "backend/tests/fixtures/documents/untrusted.md",
    "data/fixtures/foundation.json", "data/fixtures/evaluation/candidates.json",
    "data/fixtures/evaluation/station-v1.md", "data/fixtures/evaluation/station-v2.md",
    "docs/architecture.md", "docs/database-authorization.md", "docs/evaluation-registry.md",
    "docs/model-trial.md", "docs/retrieval.md", "docs/windows-release.md", "docs/windows-setup.md",
    "shared/COMMON_API.yaml", "shared/SOURCES.md", "shared/core.sql",
}
RELEASE_FILES = {"docs/windows-release.md", "scripts/windows_release.py", "scripts/restore_checks.py"}
MANIFEST = "RELEASE-MANIFEST.json"


def included(name):
    path = PurePosixPath(name)
    return (name in ROOT_FILES | SUPPORT_FILES
            or path.suffix in SOURCE_TYPES.get(path.parent.as_posix(), set())
            or path.parent.as_posix() == "backend/tests" and path.match("test_*.py"))


def package():
    # Read the existing index, never its history or configuration. Include the
    # three new E13 files so the supervisor can verify before committing.
    tracked = run_probe(["git", "ls-files", "--cached", "-z"], timeout=10)
    if tracked.returncode:
        raise ProbeError("release packaging needs the source checkout")
    paths = {name for name in tracked.stdout.split("\0") if included(name)} | RELEASE_FILES
    if not (ROOT_FILES | SUPPORT_FILES) <= paths:
        raise ProbeError("release source list is incomplete")

    directory = ROOT / ".cache" / "windows-release"
    if not directory.resolve().is_relative_to(ROOT):
        raise ProbeError("release output must stay inside the project")
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as scratch:
        candidate = Path(scratch) / "evidenceos-windows-rc.zip"
        members = {}
        with ZipFile(candidate, "w") as archive:
            for name in sorted(paths):
                source = ROOT / name
                if source.resolve() != source or not source.is_file():
                    raise ProbeError("release source list contains a missing or redirected file")
                data = source.read_bytes()
                archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
                members[name] = sha256(data).hexdigest()
            manifest = {"scope": "Partial LLM coverage", "distribution": "private local source candidate",
                        "sha256": members}
            archive.writestr(ZipInfo(MANIFEST), json.dumps(manifest, indent=2) + "\n")
        with ZipFile(candidate) as archive:
            if (set(archive.namelist()) != paths | {MANIFEST} or archive.testzip() is not None
                    or any(sha256(archive.read(name)).hexdigest() != digest for name, digest in members.items())):
                raise ProbeError("release archive integrity check failed")
        digest = sha256(candidate.read_bytes()).hexdigest()
        output = directory / f"evidenceos-windows-rc-{digest[:12]}.zip"
        candidate.replace(output)
    print(f"Private release archive {output.relative_to(ROOT).as_posix()}")
    print(f"SHA-256 {digest}")
    return 0


def main():
    try:
        return package()
    except ProbeError as exc:
        print(f"Release packaging failed ({exc}).")
    except OSError:
        print("Release packaging failed (source or output unavailable).")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
