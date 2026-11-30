"""RAG의 고정 커밋에서 명부·조회 코드·J3 질문을 가져온다. 네트워크 없음."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import yaml


FILES = {"school_registry.py": "rag/school_registry.py",
         "school_registry.csv": "data/school_registry.csv",
         "school_type_policy.json": "data/school_type_policy.json"}


def sync(rag_root, revision, output):
    commit = subprocess.check_output(["git", "-C", str(rag_root), "rev-parse", f"{revision}^{{commit}}"], text=True).strip()
    def read(path):
        return subprocess.check_output(["git", "-C", str(rag_root), "show", f"{commit}:{path}"])
    data = {name: read(path) for name, path in FILES.items()}
    criteria_bytes = read("data/judgment_criteria.yaml")
    criteria = yaml.safe_load(criteria_bytes)
    school = next(c for c in criteria["conditions"] if c["id"] == "school_official")
    question = {key: school[key] for key in ("id", "jev", "kind", "question", "options")}
    question.update(criteria_version=criteria["criteria_version"], policy_version=criteria["policy_version"],
                    confidence_threshold=criteria["confidence_threshold"], unknown_option=criteria["unknown_option"])
    data["j3.json"] = (json.dumps(question, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    manifest = {"repository": "FinalProjP05-6/rag", "revision": commit,
                "criteria_source_sha256": hashlib.sha256(criteria_bytes).hexdigest(),
                "files": {name: hashlib.sha256(content).hexdigest() for name, content in data.items()}}
    output.mkdir(parents=True, exist_ok=True)
    for name, content in data.items():
        (output / name).write_bytes(content)
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rag_root", type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "app/worker/school_registry_snapshot")
    args = parser.parse_args()
    sync(args.rag_root, args.revision, args.output)
