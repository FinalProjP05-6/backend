"""검토된 조건 문맥을 정책·문서·실행·원본 묶음에 연결한다. 기본값은 미제공이다."""

import hashlib
import json

from app.worker.bundle import bundle_sha256
from app.worker.automatic_context import DocumentApproval, build_text_context, VERSION, IMAGE_CONDITIONS


class DecisionContextError(ValueError):
    pass


class DecisionContexts:
    def __init__(self, path):
        try:
            raw = path.read_bytes()
            if len(raw) > 8_000_000:
                raise ValueError()
            data = json.loads(raw)
            schema = data.get("schema_version")
            if schema == "be-decision-context-v1":
                if set(data) != {"schema_version", "records"}: raise ValueError()
            elif schema == "be-decision-context-v2":
                if set(data) != {"schema_version", "records", "document_approvals"}: raise ValueError()
            else: raise ValueError()
            self.approvals = {}
            for entry in data.get("document_approvals", []):
                approval = DocumentApproval.model_validate(entry)
                target = {"kind": "document", **approval.target}
                key = self._key("document_approval", target, approval.policy, approval.bundle_sha256, approval.submission_id)
                if key in self.approvals: raise ValueError()
                self.approvals[key] = approval
            self.records = {}
            for row in data["records"]:
                if (set(row) != {"condition_id", "target", "policy", "bundle_sha256", "context", "submission_id"}
                        or not isinstance(row["context"], dict) or not isinstance(row["submission_id"], str)
                        or not row["submission_id"].strip()):
                    raise ValueError()
                key = self._key(row["condition_id"], row["target"], row["policy"], row["bundle_sha256"], row["submission_id"])
                if key in self.records:
                    raise ValueError()
                self.records[key] = row["context"]
        except (OSError, ValueError, KeyError, TypeError):
            raise DecisionContextError("조건 문맥 파일의 구조 또는 연결이 올바르지 않습니다.") from None
        self.version = hashlib.sha256(raw + VERSION.encode()).hexdigest()

    @staticmethod
    def _key(condition_id, target, policy, digest, submission_id):
        return json.dumps([condition_id, target, policy, digest, submission_id], sort_keys=True, ensure_ascii=False)

    def resolve(self, condition_id, target, policy, bundle, submission_id, *, source_path=None, method=None,
                approval_sha256=None):
        """approval_sha256: HR 정정(#138)을 얹은 묶음이면 정정 전 판독 묶음의 해시. 정정은 검토 값만 바꾸고
        원문 근거(외부 전송 승인 대상)는 그대로라 같은 승인·문맥을 찾는다. 없으면 받은 묶음의 해시."""
        if condition_id == "doc_seal":
            return {}
        digest = approval_sha256 or bundle_sha256(bundle["extraction"], bundle["review"])
        if condition_id == "item_class" and target.get("kind") == "source_item":
            document_target = {k:v for k,v in target.items() if k != "item_id"} | {"kind":"document"}
            key = self._key("document_approval", document_target, policy.model_dump(mode="json"),
                digest, submission_id)
            approval = self.approvals.get(key)
            if approval is None or approval.text is None:
                return {}
            return {"external_text_reviewed": approval.text.external_text_reviewed,
                    "text_origin": approval.text.text_origin, "approved_evidence_ids": approval.text.evidence_ids}

        key = self._key(condition_id, target, policy.model_dump(mode="json"), digest, submission_id)
        # 원문 객체를 공유하지 않는다. 이전 제출본·정책의 문맥으로 대체하지 않는다.
        if key in self.records:
            return json.loads(json.dumps(self.records[key], ensure_ascii=False))
        approval_key = self._key("document_approval", target, policy.model_dump(mode="json"), digest, submission_id)
        approval = self.approvals.get(approval_key)
        from app.worker import vehicle_context
        if vehicle_context.is_vehicle(bundle) and condition_id in vehicle_context.TEXT_CONDITIONS:
            # 자동차등록증(#127): 같은 승인 범위에서 조건별(문서 종류·소유자 칸) 발췌를 고른다.
            return vehicle_context.text_context(condition_id, bundle, approval.text if approval else None)
        if condition_id in IMAGE_CONDITIONS:
            from app.worker.decision_material import build_image_context
            return build_image_context(condition_id, bundle, approval, source_path)
        return build_text_context(condition_id, bundle, approval, method=method)

    def bind_source(self, storage_key, approval_sha256=None, known_names=()):
        # known_names is for automatic upload preparation only; reviewed approvals are fixed per document.
        return BoundContexts(self, storage_key, approval_sha256)


class BoundContexts:
    def __init__(self, parent, storage_key, approval_sha256=None):
        self.parent, self.storage_key, self.approval_sha256 = parent, storage_key, approval_sha256
        self.version = parent.version

    def resolve(self, condition_id, target, policy, bundle, submission_id, *, method=None):
        approved = self.approval_sha256
        if condition_id not in IMAGE_CONDITIONS or not self.storage_key:
            return self.parent.resolve(condition_id,target,policy,bundle,submission_id,method=method,
                                       approval_sha256=approved)
        prepared = self.parent.resolve(condition_id,target,policy,bundle,submission_id,approval_sha256=approved)
        if prepared: return prepared  # Existing v1 reviewed material, already bound.
        key = self.parent._key("document_approval", target, policy.model_dump(mode="json"),
            approved or bundle_sha256(bundle["extraction"],bundle["review"]),submission_id)
        approval = self.parent.approvals.get(key)
        spec = approval.images.get(condition_id) if approval else None
        if not spec or not spec.external_image_reviewed or not spec.region_confirmed: return {}
        from app.storage import get_storage
        with get_storage().local_copy(self.storage_key) as path:
            return self.parent.resolve(condition_id,target,policy,bundle,submission_id,source_path=path,
                                       approval_sha256=approved)
