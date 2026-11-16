"""현업 정책 검증·변경 미리보기. 파일 I/O는 명령 진입점에서만 수행한다."""

import argparse
import json
from pathlib import Path

from .policy_compiler import compile_authoring_bytes, compiled_policy_bytes

from .errors import PolicyValidationError, RuleEngineError, describe_policy_error
from .policy_authoring import AuthoringPolicy, validate_authoring_policy
from .policy_loader import parse_policy_yaml, read_policy_file


def _changes(before, after, path="") -> list[str]:
    """고정 ID로 비교하여 표시명 변경이나 행 정렬을 대상 변경으로 오인하지 않는다."""
    if isinstance(before, list) and isinstance(after, list):
        if all(isinstance(row, dict) and "id" in row for row in before + after):
            before = {row["id"]: row for row in before}
            after = {row["id"]: row for row in after}
        else:
            paths = []
            for index in range(max(len(before), len(after))):
                child = f"{path}.{index}"
                if index >= len(before) or index >= len(after):
                    paths.append(child)
                else:
                    paths.extend(_changes(before[index], after[index], child))
            return paths
    if isinstance(before, dict) and isinstance(after, dict):
        paths = []
        for key in sorted(before.keys() | after.keys()):
            child = f"{path}.{key}" if path else key
            if key not in before or key not in after:
                paths.append(child)
            else:
                paths.extend(_changes(before[key], after[key], child))
        return paths
    return [] if type(before) is type(after) and before == after else [path]


def review_authoring_policy(data, *, previous=None) -> dict:
    """전달된 데이터만 검증한다. 실행 정책을 생성하거나 신청을 판정하지 않는다."""
    policy = validate_authoring_policy(data)
    baseline = validate_authoring_policy(previous) if previous is not None else None
    return _review(policy, baseline)


def _review(policy: AuthoringPolicy, baseline: AuthoringPolicy | None) -> dict:
    if baseline is not None and baseline.program_code != policy.program_code:
        raise PolicyValidationError("같은 지원 종류의 정책끼리 비교하세요.")
    blockers = ["검토된 실행 연결 설정을 함께 제공하여 정책을 컴파일하고 입력 계약을 확인해야 합니다."]
    if policy.policy_version is None:
        blockers.append("새 규정 버전이 확정되지 않았습니다.")
    if policy.review_status != "검토완료":
        blockers.append("현업 검토가 완료되지 않았습니다.")
    if policy.pending_conditions:
        blockers.append("원문 근거가 확인되지 않은 보류 조건이 있습니다.")
    for binding in policy.inputs:
        if binding.fact_key is None:
            blockers.append(f"입력 {binding.label}({binding.id}): BE fact 키가 미연결입니다.")
    selectors = [(row.id, row.selector) for row in policy.benefits]
    selectors += [(f"{benefit.id}.{row.id}", row.selector) for benefit in policy.benefits for row in benefit.term_limits]
    selectors += [(f"{condition.id}.{row.id}", row.selector) for condition in policy.conditions for row in condition.limits]
    for row_id, selector in selectors:
        if selector is None or selector.equals is None:
            blockers.append(f"대상 {row_id}: 입력의 대상 구분 값이 미확정입니다.")
    for condition in policy.conditions:
        if condition.count_limit is not None and condition.count_limit.scope is None:
            blockers.append(f"조건 {condition.id}: 횟수 집계 범위가 미확정입니다.")
        for limit in condition.limits:
            if limit.status == "현업확인필요":
                blockers.append(f"한도 {condition.id}.{limit.id}: 금액·기간·기준 자료 확인이 필요합니다.")
    # 문장·예외를 처리하지 않고 누락하는 실행 정책을 생성하지 않는다.
    blocked_conditions = [
        {"id": row.id, "label": row.label, "reason": "실행 검사·AI 연결과 예외 처리 확인이 필요합니다."}
        for row in policy.conditions
    ]
    if policy.open_questions:
        blockers.append("미확정 질문에 대한 현업·BE·RAG 확인이 필요합니다.")
    normalized = policy.model_dump()
    previous_data = baseline.model_dump() if baseline is not None else None
    changed_fields = _changes(previous_data, normalized) if baseline is not None else []
    return {
        "schema_version": "policy-authoring-review-v2-draft",
        "validation_status": "valid",
        "execution_ready": False,
        "blockers": blockers,
        "blocked_conditions": blocked_conditions,
        "pending_conditions": [row.id for row in policy.pending_conditions],
        "normalized_policy": normalized,
        "options": {row.id: row.options for row in policy.conditions if row.options},
        "changed_fields": changed_fields,
        "conditions_to_recheck": [row.id for row in policy.conditions] if changed_fields else [],
        "comparison_performed": baseline is not None,
    }


def review_policy_bytes(content: bytes, *, bindings=None, previous=None):
    """원본 바이트와 실행 연결을 함께 검토한다. 파일 저장은 호출자의 책임이다."""
    report = review_authoring_policy(parse_policy_yaml(content), previous=previous)
    report["compilation_status"] = "not_requested"
    loaded = None
    if bindings is not None:
        try:
            loaded = compile_authoring_bytes(content, bindings)
        except RuleEngineError as error:
            info = describe_policy_error(error)
            report["compilation_status"] = "blocked"
            report["compile_error"] = {"code": info.code, "message": info.message}
        else:
            report.update(execution_ready=True, compilation_status="compiled", blockers=[], blocked_conditions=[],
                          runtime_policy=loaded.definition.model_dump(mode="json"),
                          runtime_policy_ref=loaded.ref.model_dump())
    return report, loaded


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="정책 형식·입력 연결·실행 보류 사유를 확인합니다.")
    parser.add_argument("policy", help="검토할 YAML 파일")
    parser.add_argument("--previous", help="비교할 이전 YAML(동일 작성용 버전)")
    parser.add_argument("--json", action="store_true", help="구조화된 검토 결과 출력")
    parser.add_argument("--require-executable", action="store_true", help="실행 불가 상태도 실패로 반환")
    parser.add_argument("--bindings", help="개발자가 검토한 실행 연결 YAML")
    parser.add_argument("--runtime-output", help="검증된 실행 정책 저장 경로(--bindings 필요)")
    args = parser.parse_args(argv)
    if args.runtime_output and not args.bindings:
        parser.error("실행 정책 저장에는 --bindings가 필요합니다.")
    try:
        content = read_policy_file(args.policy)
        previous = parse_policy_yaml(read_policy_file(args.previous)) if args.previous else None
        bindings = parse_policy_yaml(read_policy_file(args.bindings)) if args.bindings else None
        report, loaded = review_policy_bytes(content, bindings=bindings, previous=previous)
        if args.runtime_output and loaded is not None:
            output = Path(args.runtime_output)
            sources = {Path(args.policy).resolve(), Path(args.bindings).resolve()}
            if args.previous:
                sources.add(Path(args.previous).resolve())
            if output.resolve() in sources:
                raise PolicyValidationError("작성 정책·실행 연결·이전 정책 원본을 출력 파일로 덮어쓸 수 없습니다.")
            output.write_bytes(compiled_policy_bytes(loaded))
    except (RuleEngineError, OSError) as error:
        info = describe_policy_error(error)
        message = str(error) if isinstance(error, PolicyValidationError) else info.message
        failure = {"validation_status": "invalid", "execution_ready": False, "error": {"code": info.code, "message": message}}
        print(json.dumps(failure, ensure_ascii=False) if args.json else f"검증 실패: {message}")
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("작성 형식·실행 설정 검증: 통과 / HR 승인·워커 연결 별도" if report["execution_ready"] else "작성 형식 검증: 통과 / 실제 실행: 보류")
        if report["comparison_performed"]:
            print(f"변경된 항목: {len(report['changed_fields'])}개")
            for field in report["changed_fields"]:
                print(f"  - {field}")
        if report["changed_fields"]:
            print("변경의 실행 영향 연결이 확정되기 전까지 모든 조건을 재검토합니다.")
        if "compile_error" in report:
            print("실행 변환 보류: " + report["compile_error"]["message"])
        print("실행 보류 사유:")
        for reason in report["blockers"]:
            print(f"  - {reason}")
        print(f"검사·계산에 연결되지 않은 조건: {len(report['blocked_conditions'])}개")
    return 2 if (args.require_executable or args.bindings) and not report["execution_ready"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
