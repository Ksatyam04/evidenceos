"""Bind the original synthetic candidate set to uploaded source versions."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from scripts.project import ROOT


FIXTURE = ROOT / "data" / "fixtures" / "evaluation"


def draft_payload(collection_id, sources):
    draft = json.loads((FIXTURE / "candidates.json").read_text(encoding="utf-8"))
    if draft["status"] != "unreviewed_candidates":
        raise ValueError("expected the unreviewed candidate set")
    source_ids = {}
    headings = {}
    tenants = set()
    documents = set()
    for label, source in zip(("v1", "v2"), sources, strict=True):
        info = source["data"]
        # Git may check out text with CRLF on Windows. Accept either byte
        # representation of these two original fixture files.
        raw = (FIXTURE / f"station-{label}.md").read_bytes().replace(b"\r\n", b"\n")
        hashes = {sha256(content).hexdigest() for content in (raw, raw.replace(b"\n", b"\r\n"))}
        if source["kind"] != "source_version" or info["label"] != label or info["source_sha256"] not in hashes:
            raise ValueError("source version does not match the synthetic manual")
        source_ids[label] = str(UUID(source["id"]))
        tenants.add(UUID(source["tenant_id"]))
        documents.add(UUID(info["document_id"]))
        for section in info["sections"]:
            key = (label, section["heading"].casefold())
            if key in headings:
                raise ValueError("manual has an ambiguous supporting heading")
            headings[key] = str(UUID(section["id"]))
    if len(tenants) != 1 or len(documents) != 1 or len(set(source_ids.values())) != 2:
        raise ValueError("expected two revisions of one tenant's synthetic manual")
    return {
        "collection_id": str(UUID(str(collection_id))),
        "name": draft["name"],
        "kind": "gold",
        "items": [{
            "family_id": item["family_id"],
            "split": item["split"],
            "question": item["question"],
            "labels": {
                "document_version_ids": [source_ids[label] for label in item["version_labels"]],
                "section_ids": [headings[(label, heading.casefold())]
                                for label, heading in item["supporting_headings"]],
                "answerable": item["answerable"],
                "supported_claims": item["supported_claims"],
            },
        } for item in draft["items"]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection_id", type=UUID)
    parser.add_argument("v1_response", type=Path)
    parser.add_argument("v2_response", type=Path)
    args = parser.parse_args()
    try:
        sources = [json.loads(path.read_text(encoding="utf-8-sig")) for path in (args.v1_response, args.v2_response)]
        print(json.dumps(draft_payload(args.collection_id, sources), indent=2))
    except (KeyError, TypeError, ValueError, OSError):
        parser.exit(1, "Could not bind the two synthetic source versions. Check labels, bytes and response files.\n")


if __name__ == "__main__":
    main()
