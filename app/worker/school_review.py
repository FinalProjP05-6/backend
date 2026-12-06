"""RAG 명부 조회와 선택적 J3 기관 유형 판단의 BE 연결. I/O는 시작 시에만 한다."""

import hashlib
import importlib.util
import json
from pathlib import Path

from app.rule_engine.policy_schemas import AllowedValuesCheck
from app.rule_engine.policy_loader import parse_policy_yaml
from app.rule_engine.schemas import Value
from app.worker.jev_questions import runtime_questions


SCHOOL_FACT = "registry.school_type"
VERSION = "be-school-review-v2"
SNAPSHOT = Path(__file__).with_name("school_registry_snapshot")


class SchoolRegistryError(ValueError):
    pass


class SchoolReview:
    def __init__(self, directory=SNAPSHOT):
        try:
            manifest_bytes = (directory / "manifest.json").read_bytes()
            manifest = json.loads(manifest_bytes)
            names = {"school_registry.py", "school_registry.csv", "school_type_policy.json", "j3.yaml"}
            if set(manifest["files"]) != names:
                raise ValueError()
            for name in names:
                content = (directory / name).read_bytes()
                if hashlib.sha256(content).hexdigest() != manifest["files"][name]:
                    raise ValueError()
            spec = importlib.util.spec_from_file_location("_pinned_school_registry", directory / "school_registry.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.registry = module.SchoolRegistry(str(directory), include_demo=False)
            self.question = parse_policy_yaml((directory / "j3.yaml").read_bytes())
            if (not self.registry.rows or self.question["id"] != "school_official"
                    or self.question["kind"] != "Choice" or len(set(self.question["options"])) < 2
                    or not 0 <= self.question["confidence_threshold"] <= 1):
                raise ValueError()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise SchoolRegistryError("학교 명부 스냅샷의 구조 또는 해시가 올바르지 않습니다.") from None
        self.provenance = {"repository": manifest["repository"], "revision": manifest["revision"],
                           "snapshot_sha256": hashlib.sha256(manifest_bytes).hexdigest(), "adapter_version": VERSION}
        self.version = f"{VERSION}:{self.provenance['snapshot_sha256']}"

    def prepare(self, facts, *, conditions, school_field=None, evidence_ids=None):
        """조회 사실을 만든다. 지원 범위는 선택한 정책의 허용 종류에서만 읽는다."""
        value = facts.get("document.school_name")
        refs = value.evidence_refs if value else []
        record = {"source": "rag_school_registry", "provenance": self.provenance,
                  "lookup": None, "j3_request": None, "j3_response": None,
                  "status": "review", "reason": "학교명을 확정할 수 없습니다."}
        def result(state="unavailable", raw=None):
            return Value(state=state, value=raw, reason=record["reason"], method=VERSION, evidence_refs=refs), record
        if (value is None or value.state != "available" or type(value.value) is not str
                or not value.value.strip() or not refs):
            return result()
        if evidence_ids is not None and any(ref.evidence_id not in evidence_ids for ref in refs):
            record["reason"] = "학교명 근거가 현재 추출 결과에 연결되지 않습니다."
            return result()
        lookup = self.registry.lookup(value.value, top_k=len(self.registry.rows))
        record["lookup"] = lookup
        # 원문 표지어가 정규화 과정에서 사라져도 부설기관을 본교로 승격하지 않는다.
        raw_name = (school_field or {}).get("raw_value")
        flags = set(lookup["sub_unit_flags"])
        flags.update(word for word in self.registry.policy["sub_unit_keywords"]
                     if isinstance(raw_name, str) and word in raw_name)
        if flags:
            lookup["sub_unit_flags"] = sorted(flags)
            lookup["next"] = "jev_J3"
        candidates = lookup["candidates"]
        allowed = [block for c in conditions if c.id == "school_official" for block in c.checks
                   if isinstance(block, AllowedValuesCheck) and block.field == SCHOOL_FACT and not block.when]
        supported = set.intersection(*(set(block.values) for block in allowed)) if allowed else set()
        # 같은 학교명·종류의 복수 캠퍼스 레코드는 같은 기관 종류 근거로 묶는다.
        # 서로 다른 학교명·종류나 유사 일치는 이 묶음으로 확정하지 않는다.
        identities = {(c["school_name"], c["school_type"]) for c in candidates}
        exact_identity = (bool(candidates) and len(identities) == 1 and not flags and all(
            c["match_type"] in {"exact", "base_name"} and not c["is_synthetic"] for c in candidates))
        if exact_identity:
            candidate = candidates[0]
            if candidate["type_status"] == "eligible_candidate" and candidate["school_type"] in supported:
                record.update(status="verified_candidate", reason="명부의 단일 학교 후보와 선택 정책의 학교 종류가 일치합니다.")
                return result("available", candidate["school_type"])
            record["reason"] = "학교명은 명부와 일치하지만 학교 종류가 선택 정책의 허용 범위에 해당하는지 확인해야 합니다."
            return result()
        record["reason"] = "학교 동일성·기관 유형 또는 선택 정책의 적용 범위를 확인해야 합니다."
        if lookup["next"] == "jev_J3":
            template = self.question["question"].replace("{fields.school_name}", "state.school_name").replace(
                "{school_lookup.candidates}", "state.candidates")
            record["j3_request"] = {
                "condition_id": "school_official", "kind": "Choice",
                "instructions": runtime_questions().school_registry_preamble + template,
                "options": self.question["options"],
                "criteria_version": self.question["criteria_version"],
                "criteria_policy_version": self.question["policy_version"],
                "confidence_threshold": self.question["confidence_threshold"],
                "unknown_option": self.question["unknown_option"],
                "state": {"school_name": value.value, "raw_school_name": raw_name,
                          "candidates": candidates, "sub_unit_flags": sorted(flags)},
            }
        return result()
