"""적용 기간이 있는 조건표(TermTimeline).

1차 구현은 조건 10개를 '값 하나'로만 들고 있었다. 그래서 변경계약으로 요율이 바뀌거나,
사이드레터로 이 투자자만 다른 요율을 쓰거나, 키맨 사건으로 투자기간이 일찍 끝나는 경우를
표현할 수 없었다(외부 평가 3·6번 지적).

2차 구현에서는 조건마다 '언제부터, 어느 문서 근거로' 적용되는 값인지를 목록으로 들고 있다.
    field -> [ {value, from, kind, doc, section, quote}, ... ]   (from 오름차순, 같은 날이면 뒤에 온 것이 우선)
kind: lpa < amendment < side_letter < notice < human  (우선순위 순서)
"""
from __future__ import annotations

import copy
from datetime import date

from .money import D, to_date

KIND_RANK = {"lpa": 0, "amendment": 1, "side_letter": 2, "notice": 3, "human": 4}

FIELD_TYPES = {
    "commitment": "money",
    "initial_closing": "date",
    "investment_period_end": "date",
    "mgmt_rate_ip": "rate",
    "mgmt_rate_post": "rate",
    "post_ip_basis": "enum",
    "day_count": "int",
    "offset_pct": "rate",
    "org_cap_pct": "rate",
    "hurdle": "rate",
    "carry": "rate",
    "catchup": "rate",
}
FIELD_KO = {
    "commitment": "약정액",
    "initial_closing": "최초 클로징일",
    "investment_period_end": "투자기간 종료일",
    "mgmt_rate_ip": "투자기간 중 관리보수율",
    "mgmt_rate_post": "투자기간 후 관리보수율",
    "post_ip_basis": "투자기간 후 보수 기준금액",
    "day_count": "연 일수 기준",
    "offset_pct": "보수 상계 비율",
    "org_cap_pct": "설립비용 한도(약정액 대비)",
    "hurdle": "기준수익률",
    "carry": "성과보수율",
    "catchup": "캐치업 비율",
}


def show_value(field: str, value) -> str:
    """사람이 읽는 글(내부 메모·질의서·조건 결정 메모)에 쓸 값. 요율 조건만 %로(0.0175 → 1.75%), 다른 조건은 저장된 글자 그대로.
    저장된 값·계산·조건표 지문에는 쓰지 않는다(표시 전용, C)."""
    if value is None:
        return "없음"
    if FIELD_TYPES.get(field) == "rate":
        try:
            d = D(str(value)) * 100
        except Exception:
            return str(value)
        return f"{d:.4f}".rstrip("0").rstrip(".") + "%"
    return str(value)


def typed(field: str, value):
    t = FIELD_TYPES[field]
    if value is None:
        return None
    if t in ("money", "rate"):
        return D(str(value))
    if t == "date":
        return to_date(value)
    if t == "int":
        return int(value)
    return str(value)


class Terms:
    """조건표 타임라인. 계산 엔진은 이 객체의 at()만 사용한다."""

    def __init__(self, timeline: dict):
        self.timeline = {k: sorted(v, key=lambda e: (to_date(e.get("from")) or date.min, KIND_RANK[e["kind"]]))
                         for k, v in timeline.items()}

    def to_json(self) -> dict:
        return copy.deepcopy(self.timeline)

    def entries(self, field: str) -> list:
        return self.timeline.get(field, [])

    def at(self, field: str, day: date | None = None):
        """day 시점에 적용되는 값. day가 None이면 가장 마지막(최종) 값."""
        return typed(field, self.entry_at(field, day)["value"])

    def entry_at(self, field: str, day: date | None = None) -> dict:
        """day 시점에 적용되는 조건표 항목(값·근거 문서·조항·인용) 자체."""
        # 우선순위: 사람 수정 > 통지 > 사이드레터 > 변경계약(시행일이 늦을수록 우선) > LPA
        best, best_key = None, None
        for e in self.entries(field):
            f = to_date(e.get("from"))
            if day is None or f is None or f <= day:
                key = (KIND_RANK[e["kind"]], f or date.min)
                if best_key is None or key >= best_key:
                    best, best_key = e, key
        if best is None:
            raise KeyError(f"조건 '{field}'이 조건표에 없습니다")
        return best

    # ---- 원인 가설에서 쓰는 변형 도구 (원본은 건드리지 않고 사본을 만든다)
    def without_kind(self, kind: str) -> "Terms":
        tl = {k: [e for e in v if e["kind"] != kind] or v[:1] for k, v in self.timeline.items()}
        return Terms(tl)

    def with_value(self, field: str, value, kind: str = "human") -> "Terms":
        tl = copy.deepcopy(self.timeline)
        tl[field] = [{"value": str(value), "from": None, "kind": kind}]
        return Terms(tl)

    def change_points(self) -> list[date]:
        pts = set()
        for v in self.timeline.values():
            for e in v:
                if e.get("from"):
                    pts.add(to_date(e["from"]))
        return sorted(pts)


def simple_terms(**kw) -> Terms:
    """테스트용: 값 하나짜리 조건표를 만든다."""
    return Terms({k: [{"value": str(v), "from": None, "kind": "lpa"}] for k, v in kw.items()})
