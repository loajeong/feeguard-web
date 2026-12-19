"""근거 조항 고르기(C) — 원인 후보마다 '그 분기(분배일) 계산에 실제로 적용된 조건표 항목'을 고른다.

계산하지 않는다. 승인된 조건표(approval.timeline)에 저장된 문서·조항·쪽·원문 인용을 그대로 쓰고, 새로 짓거나 요약하지 않는다.
  · 원인 가설 → 확인할 조건: 아래 CAUSE_FIELDS(고정 표). 원인 가설의 clause_keys는 쓰지 않는다(그 분기에 쓰이지 않은 조건도 들어 있음).
  · 그 조건이 그 분기에 쓰인 날: calc.field_use_days()(계산식과 같은 판정). 날마다 Terms.entry_at()으로 실제 적용된 항목을 찾는다.
  · 같은 항목이 이어지는 날은 한 기간으로 묶는다 → 분기 중간에 바뀌면 바뀌기 전·후 항목이 기간과 함께 각각 나온다.
  · 승인자 수정값(kind = human)은 계약서 원문이 아니므로 원문 인용 자리에 쓰지 않는다.
보고서(report.py)와 웹 화면(webapp/core.py)이 같은 함수를 쓴다. 결과(results)에는 저장하지 않는다.
"""
from __future__ import annotations

from datetime import timedelta

from . import calc
from .money import to_date
from .terms import FIELD_KO, Terms, show_value

# 원인 가설 → 근거로 보여 줄 조건(그 분기·분배일에 쓰인 것만 실제로 나옴)
CAUSE_FIELDS = {
    "basis_switch_missed": ["post_ip_basis", "investment_period_end"],
    "rate_step_missed": ["mgmt_rate_post", "investment_period_end"],
    "day_count_360": ["day_count"],
    "offset_missed": ["offset_pct"], "offset_rate_50": ["offset_pct"], "offset_rate_80": ["offset_pct"],
    "offset_rate_100": ["offset_pct"], "carryforward_dropped": ["offset_pct"],
    "side_letter_ignored": ["mgmt_rate_ip", "mgmt_rate_post"],
    "amendment_ignored": ["mgmt_rate_ip", "mgmt_rate_post"],
    "key_person_ignored": ["investment_period_end"],
    "org_excess_not_reduced": ["org_cap_pct"],
    "invested_capital_stale": ["post_ip_basis"],
    "hurdle_simple_interest": ["hurdle"],
    "carry_on_total_profit": ["carry", "hurdle", "catchup"],
    "catchup_skipped": ["catchup", "carry"],
}
END_ONLY = {"investment_period_end", "offset_pct", "org_cap_pct"}     # 분기 말 하루에만 쓰이는 조건

FIELD_EN = {"commitment": "commitment", "initial_closing": "initial closing date", "investment_period_end": "end of investment period",
            "mgmt_rate_ip": "management fee rate (investment period)", "mgmt_rate_post": "management fee rate (post-investment period)",
            "post_ip_basis": "post-investment period fee basis", "day_count": "day count basis", "offset_pct": "fee offset percentage",
            "org_cap_pct": "organisational expenses cap", "hurdle": "preferred return (hurdle)", "carry": "carried interest rate",
            "catchup": "catch-up rate"}
# 보수 기준금액 값(저장된 코드) → 사람이 읽는 이름. 한국어는 웹 조건표(webapp/display.py VALUE_KO)와 같은 이름. 원문 인용은 바꾸지 않는다
BASIS_KO = {"invested_capital": "투자잔액 기준", "commitment": "약정액 기준"}
BASIS_EN = {"invested_capital": "Net Invested Capital", "commitment": "Capital Commitment"}
KIND_KO = {"lpa": "본계약(LPA)", "amendment": "변경계약", "side_letter": "사이드레터", "notice": "통지"}
KIND_EN = {"lpa": "Limited Partnership Agreement", "amendment": "Amendment", "side_letter": "Side Letter", "notice": "Notice"}


def _fields(hypotheses) -> list[str]:
    out = []
    for h in hypotheses:
        for f in CAUSE_FIELDS.get(h, []):
            if f not in out:
                out.append(f)
    return out


def _item(f, e, days, *, quarter=None, dist=False) -> dict:
    whole = bool(quarter) and days[0] == to_date(quarter["start"]) and days[-1] == to_date(quarter["end"]) and \
        len(days) == (to_date(quarter["end"]) - to_date(quarter["start"])).days + 1
    end_only = bool(quarter) and f in END_ONLY and len(days) == 1 and days[0] == to_date(quarter["end"])
    return {"field": f, "value": e.get("value"), "kind": e.get("kind"), "doc": e.get("doc"), "section": e.get("section"),
            "page": e.get("page"), "quote": e.get("quote"), "start": days[0].isoformat(), "end": days[-1].isoformat(),
            "dates": [d.isoformat() for d in days] if dist else None, "whole": whole, "end_only": end_only,
            "human": e.get("kind") == "human"}


def _group(t: Terms, f: str, days, **kw) -> list[dict]:
    """쓰인 날마다 적용 항목을 찾고, 같은 항목이 이어지는 날을 한 기간으로 묶는다(분배일은 날짜 목록으로)."""
    out, cur, run = [], None, []
    for d in days:
        try:
            e = t.entry_at(f, d)
        except KeyError:
            continue
        contiguous = kw.get("dist") or (run and d - run[-1] == timedelta(days=1))
        if cur is e and (not run or contiguous):
            run.append(d)
            continue
        if cur is not None:
            out.append(_item(f, cur, run, **kw))
        cur, run = e, [d]
    if cur is not None:
        out.append(_item(f, cur, run, **kw))
    return out


def quarter_evidence(timeline: dict, quarter: dict, hypotheses) -> list[dict]:
    """관리보수 원인 후보 1개(가설 목록)의 근거: 그 분기 계산에 실제로 적용된 조건표 항목들."""
    t = Terms(timeline)
    use = calc.field_use_days(t, [quarter])
    out = []
    for f in _fields(hypotheses):
        if use.get(f):
            out += _group(t, f, use[f], quarter=quarter)
    return out


def carry_evidence(timeline: dict, dates, hypotheses) -> list[dict]:
    """성과보수 원인 후보 1개의 근거: 그 분배일(과거 분배일 포함)의 기준수익률·성과보수율·캐치업 항목."""
    t = Terms(timeline)
    ds = sorted({to_date(d) for d in dates})
    out = []
    for f in _fields(hypotheses):
        out += _group(t, f, ds, dist=True)
    return out


def carry_dates(carry: dict) -> list[str]:
    """성과보수 계산에 쓰인 분배일: 과거 분배일 + 이번 분배일."""
    return [h["date"] for h in carry.get("history") or []] + [carry["date"]]


def _sec_ko(s) -> str:
    s = str(s or "").strip()
    return s if s.startswith(("Section", "¶", "§")) else f"§{s}" if s else "조항 기록 없음"


def _sec_en(s) -> str:
    s = str(s or "").strip()
    if not s:
        return "section not recorded"
    if s.startswith("¶"):
        return "paragraph " + s[1:]
    if s.startswith("§"):
        return "Section " + s[1:]
    return s if s.startswith("Section") else f"Section {s}"


def _period_ko(x) -> str:
    if x["dates"] is not None:
        return f"분배일 {', '.join(x['dates'])} 기준"
    if x["end_only"]:
        return f"분기 말 기준({x['end']})"
    if x["whole"]:
        return f"분기 전체({x['start']}~{x['end']})"
    return f"{x['start']}~{x['end']}"


def _period_en(x) -> str:
    if x["dates"] is not None:
        return f"at the distribution date(s) {', '.join(x['dates'])}"
    if x["end_only"]:
        return f"as at quarter end ({x['end']})"
    if x["whole"]:
        return f"whole quarter ({x['start']} to {x['end']})"
    return f"{x['start']} to {x['end']}"


def _val(x, names) -> str:
    if x["field"] == "post_ip_basis" and x["value"] in names:
        return names[x["value"]]
    return show_value(x["field"], x["value"])


def ko_line(x) -> str:
    """내부 메모·웹 화면 한 줄."""
    label, val = FIELD_KO.get(x["field"], x["field"]), _val(x, BASIS_KO)
    if x["human"]:
        who = str(x.get("doc") or "").removeprefix("승인자 ").strip() or "기록 없음"
        return (f"승인자 입력값 {val}(계약서 원문 아님) — {label}, {_period_ko(x)} — 승인자 {who}, "
                f"사유 \"{x.get('quote') or '기록 없음'}\"")
    page = f"{x['page']}쪽" if x.get("page") else "쪽 기록 없음"
    quote = f"\"{x['quote']}\"" if x.get("quote") else "원문 기록 없음"
    return (f"{KIND_KO.get(x['kind'], x['kind'])} {x.get('doc') or '문서 기록 없음'} {_sec_ko(x.get('section'))}, {page} — "
            f"{label} {val}, {_period_ko(x)} — 원문: {quote}")


def en_line(x) -> str:
    """질의서 한 줄(승인자 사유는 쓰지 않음)."""
    label, val = FIELD_EN.get(x["field"], x["field"]), _val(x, BASIS_EN)
    if x["human"]:
        return f"value entered by the reviewer ({val}); not a provision of the documents — {label}, {_period_en(x)}"
    page = f"page {x['page']}" if x.get("page") else "page not recorded"
    quote = f"\"{x['quote']}\"" if x.get("quote") else "(text not recorded)"
    return (f"{KIND_EN.get(x['kind'], x['kind'])} ({x.get('doc') or 'document not recorded'}), {_sec_en(x.get('section'))}, {page} — "
            f"{label} {val}, {_period_en(x)}: {quote}")
