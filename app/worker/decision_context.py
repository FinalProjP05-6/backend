"""검토된 조건 문맥을 정책·문서·실행·원본 묶음에 연결한다. 기본값은 미제공이다."""

import hashlib
import json

from app.worker.bundle import bundle_sha256


class DecisionContextError(ValueError):
    pass


class DecisionContexts:
    def __init__(self, path):
        try:
            raw = path.read_bytes()
            if len(raw) > 8_000_000:
                raise ValueError()
            data = json.loads(raw)
            if set(data) != {"schema_version", "records"} or data["schema_version"] != "be-decision-context-v1":
                raise ValueError()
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
        self.version = hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _key(condition_id, target, policy, digest, submission_id):
        return json.dumps([condition_id, target, policy, digest, submission_id], sort_keys=True, ensure_ascii=False)

    def resolve(self, condition_id, target, policy, bundle, submission_id):
        key = self._key(condition_id, target, policy.model_dump(mode="json"),
                        bundle_sha256(bundle["extraction"], bundle["review"]), submission_id)
        # 원문 객체를 공유하지 않는다. 이전 제출본·정책의 문맥으로 대체하지 않는다.
        return json.loads(json.dumps(self.records.get(key, {}), ensure_ascii=False))
