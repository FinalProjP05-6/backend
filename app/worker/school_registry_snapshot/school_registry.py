"""정식 학교 확인 (조건: school_official, 규정 제4조).

이건 '검색(RAG)'이 아니라 명부 '조회'다. 학교 명부를 벡터 검색에 섞으면
규정 검색이 학교 이름 516개에 묻히므로 따로 둔다. 결과는 RAG 근거와 같은 모양으로 돌려준다.

순서: ① 부설기관 표지어 확인(평생교육원 등) → ② 이름 정리(띄어쓰기·괄호·캠퍼스·'OO대')
      → ③ 명부에서 정확히/본교 이름으로/비슷한 이름으로 찾기 → ④ 학교 종류로 1차 분류 → ⑤ 다음 처리 제안
최종 지원 대상 판단은 Rule Engine·Jev(J3)·담당자가 한다.
"""
import csv
import difflib
import json
import os
import re

_CAMPUS = re.compile(r"(\([^)]*\)|[가-힣A-Za-z0-9]*캠퍼스|분교|본교)")


def _clean(s):
    return re.sub(r"[\s·・\-]", "", s or "")


def base_name(name):
    """'명지대학교 자연캠퍼스' → '명지대학교', '고려대학교(세종)' → '고려대학교', '고려대' → '고려대학교'."""
    b = _clean(_CAMPUS.sub("", name or ""))
    if b.endswith("대") and not b.endswith("학교대"):
        b = b + "학교"
    return b


class SchoolRegistry:
    def __init__(self, data_dir, include_demo=True):
        self.rows = []
        for fn in ["school_registry.csv"] + (["school_registry_demo.csv"] if include_demo else []):
            p = os.path.join(data_dir, fn)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    self.rows += list(csv.DictReader(f))
        with open(os.path.join(data_dir, "school_type_policy.json"), encoding="utf-8") as f:
            self.policy = json.load(f)
        for r in self.rows:
            r["_full"] = _clean(r["school_name"])
            r["_base"] = base_name(r["school_name"])
        self.bases = sorted({r["_base"] for r in self.rows})

    def _type_status(self, t):
        if t in self.policy["eligible_candidate"]:
            return "eligible_candidate", "고등교육법상 학교 종류"
        if t in self.policy["review"]:
            return "review", self.policy["review"][t]
        return "review", "분류 기준에 없는 학교 종류"

    def _out(self, r, match_type):
        st, why = self._type_status(r["school_type"])
        return {"school_id": r["school_id"], "school_name": r["school_name"], "school_type": r["school_type"],
                "campus_label": r["campus_label"], "region": r["region"], "establishment": r["establishment"],
                "link_status": r["link_status"], "registry_version": r["registry_version"],
                "is_synthetic": r["is_synthetic"].lower() == "true", "sources": json.loads(r.get("sources") or "[]"),
                "match_type": match_type,
                "type_status": st, "type_reason": why}

    def lookup(self, raw_name, top_k=5):
        flags = [k for k in self.policy["sub_unit_keywords"] if k in (raw_name or "")]
        q = raw_name or ""
        for k in flags:
            q = q.replace(k, " ")
        full, base = _clean(q), base_name(q)
        cands = [self._out(r, "exact") for r in self.rows if r["_full"] == full]
        if not cands:
            cands = [self._out(r, "base_name") for r in self.rows if r["_base"] == base]
            # 캠퍼스 표기가 있으면 그 캠퍼스를 앞으로 ('고려대 세종캠퍼스' → 세종 레코드만)
            toks = [a or b for a, b in re.findall(r"([가-힣A-Za-z0-9]+)캠퍼스|\(([^)]*)\)", raw_name or "")]
            pick = [c for c in cands if any(t and t in c["school_name"] for t in toks)]
            cands = pick or cands
        if not cands and base:
            close = difflib.get_close_matches(base, self.bases, n=3, cutoff=0.85)
            cands = [self._out(r, "fuzzy") for r in self.rows if r["_base"] in close]
        cands = cands[:top_k]
        types = {c["type_status"] for c in cands}
        if flags:
            nxt, why = "jev_J3", f"부설기관·대학원 표지어({', '.join(flags)}) → 기관 유형 판단 필요 (규정 제4조 제2항·제5항)"
        elif not cands:
            nxt, why = "hr_review", "명부에 없음 → 자동 반려하지 않고 담당자 확인 (규정 제4조 제5항)"
        elif any(c["match_type"] == "fuzzy" for c in cands):
            nxt, why = "jev_J3", "이름이 비슷한 학교만 있음 → 같은 학교인지 판단 필요"
        elif types == {"eligible_candidate"}:
            nxt, why = "pass_candidate", "명부에 있고 고등교육법상 학교 종류"
        else:
            nxt, why = "hr_review", "학교 종류가 지원 대상인지 확인 필요"
        return {"evidence_type": "school", "query_raw": raw_name, "normalized": base,
                "sub_unit_flags": flags, "candidates": cands, "next": nxt, "next_reason": why,
                "caution": "명부 자동 연결은 수동 검증 전(대학알리미 2025 기준). 최종 판단 아님"}
