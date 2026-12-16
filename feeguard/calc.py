"""계산·대조·진단 엔진 (LLM 없음, Python만).

이 파일이 하는 일
  1) 관리보수 재계산  : 하루 단위 기준금액 × 그날의 요율 ÷ 연 일수
  2) 보수 상계        : 포트폴리오 수수료 × 상계율 + 설립비용 한도 초과분 + 전 분기 이월액
  3) 누적 워터폴      : 과거 분배를 순서대로 다시 배분해 이번 분배의 성과보수를 계산하고,
                         모델 이력과 실제 지급 이력을 따로 대조
  4) 대조             : 청구액 − 재계산액, 허용오차 판정
  5) 원인 진단        : 오류 가설을 적용해 청구액이 '정확히' 재현되는지 확인.
                         여러 가설이 동시에 재현하면 원인을 확정하지 않고 후보를 모두 보고(2차 변경)
  6) 독자 장부        : 우리 계산만으로 이월 잔액을 이어 붙여 기간 전체 영향을 집계(2차 변경)

정답 테스트용 정답은 oracle.py가 '다른 알고리즘'으로 따로 계산한다. 이 파일은 oracle.py를 import하지 않는다.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import date

from .money import D, ZERO, money, to_date, days, tolerance, REPLICATE_TOL, usd
from .terms import Terms

FEE_ROWS = [("gross_fee", "총 관리보수"), ("offset_applied", "상계 적용액"),
            ("net_fee", "순 관리보수"), ("cf_end", "상계 이월 잔액(분기 말)")]


# ====================================================================== 1) 관리보수
def invested_capital_on(q: dict, d: date, use_events: bool = True) -> D:
    ic = D(q["ic_open"])
    if use_events:
        for ev in q.get("ic_events", []):
            if to_date(ev["date"]) <= d:
                ic += D(ev["amount"])
    return ic


def management_fee(t: Terms, q: dict, use_ic_events: bool = True) -> dict:
    """분기 관리보수를 하루씩 계산해 더한다. 분기 중간에 기준·요율이 바뀌어도 날짜 비율대로 나뉜다."""
    start, end = to_date(q["start"]), to_date(q["end"])
    ip_end = t.at("investment_period_end", end)       # 날짜 없이 조회하면 미래 시행값까지 후보가 된다(2026-12 외부 검증 E) → 분기 말 기준
    total, ip_days, post_days = ZERO, 0, 0
    for d in days(start, end):
        dc = D(t.at("day_count", d))
        if d <= ip_end:
            basis, rate = t.at("commitment", d), t.at("mgmt_rate_ip", d)
            ip_days += 1
        else:
            basis = (invested_capital_on(q, d, use_ic_events) if t.at("post_ip_basis", d) == "invested_capital"
                     else t.at("commitment", d))
            rate = t.at("mgmt_rate_post", d)
            post_days += 1
        total += basis * rate / dc
    return {"gross_fee": money(total), "ip_days": ip_days, "post_days": post_days}


def field_use_days(t: Terms, quarters: list[dict], distribution_dates=()) -> dict:
    """조건표의 각 필드가 계산에 '실제로 쓰이는 날'(v3.4 항목 3, 승인 전 수정값 검사의 기준).
    management_fee()·quarter_fee()·org_excess()·allocate()와 같은 판정식을 쓴다:
      - 관리보수: 분기의 하루하루. 그 분기 말 기준 투자기간 종료일 이전 → 약정액·투자기간 중 요율·연 일수,
        이후 → 투자기간 후 요율·기준금액 종류·연 일수(+약정액 기준이면 약정액)
      - 분기 말: 투자기간 종료일·상계 비율·설립비용 한도·약정액
      - 분배일(이번 분배와 과거 분배 모두): 기준수익률·성과보수율·캐치업 비율
    조건표에 값이 없어 판정할 수 없는 경우(예: 투자기간 종료일이 비어 있음)는 쓰일 수 있는 필드를 모두 쓰이는 것으로 본다."""
    use: dict[str, set] = {}

    def add(f, d):
        use.setdefault(f, set()).add(d)

    def val(f, d):
        try:
            return t.at(f, d)
        except KeyError:
            return None
    for q in quarters:
        start, end = to_date(q["start"]), to_date(q["end"])
        for f in ("investment_period_end", "offset_pct", "org_cap_pct", "commitment"):
            add(f, end)
        ip_end = val("investment_period_end", end)
        for d in days(start, end):
            add("day_count", d)
            if ip_end is None or d <= ip_end:
                add("commitment", d); add("mgmt_rate_ip", d)
            if ip_end is None or d > ip_end:
                add("mgmt_rate_post", d); add("post_ip_basis", d)
                if val("post_ip_basis", d) != "invested_capital":
                    add("commitment", d)
    for d in distribution_dates:
        for f in ("hurdle", "carry", "catchup"):
            add(f, to_date(d))
    return {f: sorted(v) for f, v in use.items()}


# ====================================================================== 2) 상계·설립비용
def org_excess(t: Terms, q: dict) -> D:
    """설립비용 누계가 한도(약정액 × 한도율)를 이번 분기에 새로 넘어선 금액 → 관리보수 차감 재원."""
    qend = to_date(q["end"])
    cap = t.at("commitment", qend) * t.at("org_cap_pct", qend)
    before = D(q.get("org_expenses_cum_before", 0))
    after = before + D(q.get("org_expenses", 0))
    return money(max(ZERO, after - cap) - max(ZERO, before - cap))


def quarter_fee(t: Terms, q: dict, opening_cf, *, use_ic_events=True, apply_org=True) -> dict:
    m = management_fee(t, q, use_ic_events)
    gross = m["gross_fee"]
    offset_credit = money(D(q.get("portfolio_fees", 0)) * t.at("offset_pct", to_date(q["end"])))
    org_credit = org_excess(t, q) if apply_org else ZERO
    available = money(D(opening_cf) + offset_credit + org_credit)
    applied = min(gross, available)
    return {"gross_fee": gross, "offset_credit": offset_credit, "org_credit": org_credit,
            "cf_open": money(opening_cf), "available": available, "offset_applied": money(applied),
            "net_fee": money(gross - applied), "cf_end": money(available - applied),
            "ip_days": m["ip_days"], "post_days": m["post_days"]}


# ====================================================================== 5) 관리보수 원인 가설
# 각 가설은 (조건표, 분기자료, 기초 이월액, 계산옵션)을 '운용사가 이렇게 틀렸다면'으로 바꾼다.
def _h_basis(t, q, cf, o):   return t.with_value("post_ip_basis", "commitment"), q, cf, o
def _h_step(t, q, cf, o):
    # 투자기간 후에도 투자기간 요율을 계속 적용 (변경 이력이 있으면 마지막 투자기간 요율)
    return t.with_value("mgmt_rate_post", t.at("mgmt_rate_ip")), q, cf, o
def _h_360(t, q, cf, o):     return t.with_value("day_count", 360), q, cf, o
def _h_offmiss(t, q, cf, o): return t.with_value("offset_pct", 0), q, cf, o
def _h_cfdrop(t, q, cf, o):  return t, q, D(0), o
def _h_side(t, q, cf, o):    return t.without_kind("side_letter"), q, cf, o
def _h_amend(t, q, cf, o):   return t.without_kind("amendment"), q, cf, o
def _h_keyp(t, q, cf, o):    return t.without_kind("notice"), q, cf, o
def _h_org(t, q, cf, o):     return t, q, cf, {**o, "apply_org": False}
def _h_icstale(t, q, cf, o): return t, q, cf, {**o, "use_ic_events": False}


def _offset_variant(rate):
    def f(t, q, cf, o):
        return t.with_value("offset_pct", rate), q, cf, o
    return f


FEE_HYPOTHESES = [
    # name, 설명, 계열(같은 계열끼리는 조합하지 않음), 근거 조건
    ("basis_switch_missed", "투자기간 종료 후에도 약정액 기준으로 계산 (기준 전환 누락)", "basis", ["post_ip_basis"], _h_basis),
    ("rate_step_missed", "투자기간 종료 후 인하 요율 미반영", "rate", ["mgmt_rate_post"], _h_step),
    ("day_count_360", "연 365일이 아닌 360일 기준으로 계산", "daycount", ["day_count"], _h_360),
    ("offset_missed", "포트폴리오 수수료 상계 누락", "offset", ["offset_pct"], _h_offmiss),
    ("offset_rate_50", "상계 비율을 50%로 적용", "offset", ["offset_pct"], _offset_variant("0.5")),
    ("offset_rate_80", "상계 비율을 80%로 적용", "offset", ["offset_pct"], _offset_variant("0.8")),
    ("offset_rate_100", "상계 비율을 100%로 적용", "offset", ["offset_pct"], _offset_variant("1")),
    ("carryforward_dropped", "전 분기 미사용 상계 이월액 누락", "carryforward", ["offset_pct"], _h_cfdrop),
    ("side_letter_ignored", "사이드레터의 이 투자자 전용 조건 미반영", "doc", ["mgmt_rate_ip", "mgmt_rate_post"], _h_side),
    ("amendment_ignored", "변경계약의 조건 변경 미반영", "doc", ["mgmt_rate_ip", "mgmt_rate_post"], _h_amend),
    ("key_person_ignored", "키맨 사건에 따른 투자기간 조기 종료 미반영", "ipend", ["investment_period_end"], _h_keyp),
    ("org_excess_not_reduced", "설립비용 한도 초과분을 관리보수에서 차감하지 않음", "org", ["org_cap_pct"], _h_org),
    ("invested_capital_stale", "분기 중 투자잔액 변동(회수·상각)을 반영하지 않고 분기 초 잔액으로 계산", "ic", ["post_ip_basis"], _h_icstale),
]
HYP = {h[0]: h for h in FEE_HYPOTHESES}


def _rows_match(calc: dict, billed: dict, tol_fn) -> bool:
    return all(abs(D(billed[k]) - calc[k]) <= tol_fn(calc[k]) for k, _ in FEE_ROWS)


def _apply(names, t, q, cf):
    o = {"use_ic_events": True, "apply_org": True}
    for n in names:
        t, q, cf, o = HYP[n][4](t, q, cf, o)
    return quarter_fee(t, q, cf, **o)


def diagnose_fee(t: Terms, q: dict, opening_cf, base: dict, max_combo: int = 2) -> dict:
    """가설 1개 → 2개 조합 순으로 재계산. 청구 4개 항목이 모두 5센트 이내로 재현되는 가설만 후보로 남긴다."""
    billed = q["billed"]
    # 이 분기 계산에 아무 영향이 없는 가설은 제외(적용해도 결과가 같으면 원인이 될 수 없다)
    live = []
    for h in FEE_HYPOTHESES:
        alt = _apply([h[0]], t, q, opening_cf)
        if any(alt[k] != base[k] for k, _ in FEE_ROWS):
            live.append(h)
    tried, found = 0, []
    for size in range(1, max_combo + 1):
        for combo in itertools.combinations(live, size):
            if len({h[2] for h in combo}) < size:
                continue
            tried += 1
            names = [h[0] for h in combo]
            alt = _apply(names, t, q, opening_cf)
            if _rows_match(alt, billed, lambda _: REPLICATE_TOL):
                found.append({"hypotheses": names, "ko": [h[1] for h in combo],
                              "clause_keys": sorted({c for h in combo for c in h[3]}),
                              "replicated": {k: str(alt[k]) for k, _ in FEE_ROWS}})
        if found:
            break     # 가장 단순한 설명(가설 수가 적은 것)만 남긴다
    status = "unexplained" if not found else ("explained" if len(found) == 1 else "ambiguous")
    return {"status": status, "candidates": found, "tried": tried}


# ====================================================================== 보고서 자체 산식 점검
def statement_integrity(q: dict, prior_cf_end) -> list[dict]:
    """조건과 무관하게, 운용사 보고서 숫자끼리 산식이 맞는지 본다.
    항목마다 종류(code)·한글 설명(ko)·질의서용 영문(en)을 함께 만든다 → 요약·본문·질의서가 같은 항목에서 나온다
    (2026-12 외부 검증 H: '상계 가능액' 오류가 질의서에는 '기초 이월' 오류로 적히던 문제)."""
    b = {k: D(v) for k, v in q["billed"].items()}
    out = []
    if prior_cf_end is not None and abs(b["cf_open"] - D(prior_cf_end)) > D("0.01"):
        out.append({"code": "opening_mismatch",
                    "ko": f"기초 이월 잔액({b['cf_open']:,.2f})이 전 분기 말 잔액({D(prior_cf_end):,.2f})과 다름",
                    "en": f"the opening offset carryforward ({usd(b['cf_open'])}) does not equal the prior quarter's closing balance ({usd(prior_cf_end)})"})
    if abs(b["cf_open"] + b["offset_credit"] + b["org_credit"] - b["available"]) > D("0.01"):
        calc_av = b["cf_open"] + b["offset_credit"] + b["org_credit"]
        out.append({"code": "available_formula",
                    "ko": f"상계 가능액 = 기초 이월 + 상계 크레딧 + 설립비용 크레딧 산식 불일치(보고 {b['available']:,.2f}, 산식 {calc_av:,.2f})",
                    "en": f"offset available ({usd(b['available'])}) does not equal opening carryforward plus portfolio fee offset credit plus "
                          f"organizational expense credit ({usd(calc_av)})"})
    if abs(b["gross_fee"] - b["offset_applied"] - b["net_fee"]) > D("0.01"):
        out.append({"code": "net_formula", "ko": "순 관리보수 = 총 관리보수 − 상계 적용액 산식 불일치",
                    "en": f"net management fee ({usd(b['net_fee'])}) does not equal gross management fee less offset applied "
                          f"({usd(b['gross_fee'] - b['offset_applied'])})"})
    if abs(b["available"] - b["offset_applied"] - b["cf_end"]) > D("0.01"):
        out.append({"code": "closing_formula", "ko": "분기 말 이월 = 상계 가능액 − 상계 적용액 산식 불일치",
                    "en": f"closing offset carryforward ({usd(b['cf_end'])}) does not equal offset available less offset applied "
                          f"({usd(b['available'] - b['offset_applied'])})"})
    return out


# ====================================================================== 4) 분기 대조
def reconcile_quarter(t: Terms, q: dict, prior_billed_cf_end) -> dict:
    """원인 진단용 '분기 단위' 대조.
    기초 이월액은 운용사가 이번 분기에 적은 값이 아니라 '직전 분기 보고서의 분기 말 잔액'을 쓴다.
    그래야 이월액을 슬쩍 0으로 만든 경우(이월 누락)도 이번 분기 차이로 드러난다."""
    opening = D(prior_billed_cf_end) if prior_billed_cf_end is not None else D(q["billed"]["cf_open"])
    exp = quarter_fee(t, q, opening)
    rows, flag = [], False
    for k, label in FEE_ROWS:
        billed = D(q["billed"][k])
        diff = money(billed - exp[k])
        tol = tolerance(exp[k])
        f = abs(diff) > tol
        flag |= f
        rows.append({"field": k, "label": label, "expected": str(exp[k]), "billed": str(billed),
                     "diff": str(diff), "tolerance": str(money(tol)), "flag": f})
    integ = statement_integrity(q, prior_billed_cf_end)
    # v3.2: 상계 '구성 항목'도 재계산과 대조한다. 상계 크레딧과 설립비용 크레딧을 반대 방향으로 같은 금액만큼 바꾸면
    # 상계 가능액·적용액·순 관리보수는 그대로여서 위 4개 행과 산식 점검으로는 보이지 않았다(2026-12-12 재검증 사각지대).
    for k, ko, en in (("offset_credit", "포트폴리오 수수료 상계 크레딧", "portfolio fee offset credit"),
                      ("org_credit", "설립비용 초과분 크레딧", "organizational expense excess credit")):
        if k in q["billed"] and abs(D(q["billed"][k]) - exp[k]) > tolerance(exp[k]):
            integ.append({"code": f"component_{k}",
                          "ko": f"{ko} 보고액({D(q['billed'][k]):,.2f})이 재계산({exp[k]:,.2f})과 다름",
                          "en": f"the reported {en} ({usd(q['billed'][k])}) differs from our recalculation ({usd(exp[k])})"})
    out = {"period": q["period"], "expected": {k: str(v) for k, v in exp.items()}, "rows": rows,
           "flag": flag, "integrity": [i["ko"] for i in integ], "integrity_items": integ, "opening_used": str(opening)}
    out["diagnosis"] = diagnose_fee(t, q, opening, exp) if flag else {"status": "ok", "candidates": [], "tried": 0}
    return out


# ====================================================================== 6) 독자 장부 (기간 전체 영향)
def shadow_ledger(t: Terms, quarters: list[dict]) -> dict:
    """우리 계산만으로 분기를 이어 붙인다(운용사 잔액을 다시 가져오지 않음).
    기간 중 발생액(flow)과 종료 시점 잔액(stock)을 섞어 더하지 않도록 따로 집계한다."""
    cf = D(quarters[0]["billed"]["cf_open"])   # 첫 분기 기초 잔액만은 보고서 값을 출발점으로 쓴다(가정, 화면에 표시)
    rows, net_over = [], ZERO
    for q in quarters:
        e = quarter_fee(t, q, cf)
        over = money(D(q["billed"]["net_fee"]) - e["net_fee"])
        net_over += over
        rows.append({"period": q["period"], "shadow_net_fee": str(e["net_fee"]), "billed_net_fee": q["billed"]["net_fee"],
                     "net_overbilled": str(over), "shadow_cf_end": str(e["cf_end"]), "billed_cf_end": q["billed"]["cf_end"]})
        cf = e["cf_end"]
    cf_short = money(cf - D(quarters[-1]["billed"]["cf_end"]))
    return {"rows": rows, "opening_cf_assumed": quarters[0]["billed"]["cf_open"],
            "net_fee_overbilled_total": str(money(net_over)),       # 이미 더 낸 돈(실현)
            "carryforward_shortfall_end": str(cf_short)}           # 앞으로 차감받을 권리가 줄어든 몫(미실현)


# ====================================================================== 3) 누적 워터폴
@dataclass
class WState:
    contributions: list          # [(date, amount)]
    lp_receipts: list            # [(date, amount)]  LP가 받은 분배
    gp_carry: D = ZERO           # GP가 받은 성과보수 누계


def _hurdle_need(st: WState, t: Terms, on: date, simple: bool) -> D:
    """LP가 '원금 + 기준수익'을 다 받으려면 지금 얼마가 더 필요한가.
    H = Σ 납입ᵢ·(1+h)^(경과일/365) − Σ LP수령ⱼ·(1+h)^(경과일/365)   (단리 가설이면 (1 + h·경과일/365))
    분배일(on) 이후의 납입·수령은 그 분배 시점에 존재하지 않던 돈이므로 넣지 않는다(2026-12 외부 검증 F)."""
    h = t.at("hurdle", on)
    def grow(amount, since):
        yrs = D((on - since).days) / D(365)
        return amount * ((1 + h * yrs) if simple else (1 + h) ** yrs)
    need = sum((grow(a, d) for d, a in st.contributions if d <= on), ZERO) - \
        sum((grow(a, d) for d, a in st.lp_receipts if d <= on), ZERO)
    return max(ZERO, need)


def _paid_in(st: WState, on: date) -> D:
    """분배일(on)까지 납입된 원금 합계. 분배일 뒤의 납입은 그 분배의 배분에 영향을 주지 않는다."""
    return sum((a for d, a in st.contributions if d <= on), ZERO)


def allocate(st: WState, t: Terms, on: date, amount, variant: str | None = None) -> dict:
    """분배금 1건을 워터폴 4단계로 나눈다(상태는 바꾸지 않음).
    잔액 배정 정책(v3.4 항목 3): 운용사 몫을 먼저 센트 단위로 반올림(money: 0.5 올림)하고, 투자자 몫 = 분배 원금 − 운용사 몫.
    그래서 투자자 몫 + 운용사 몫 = 분배 원금이 항상 정확히 성립한다. 계약서에 반올림·잔액 배정 조항이 없을 때 이 도구가 쓰는
    정책이며(조항이 있으면 resolve가 계산 전에 보류), 모든 계약의 관행으로 가정하지 않는다. 원인 가설 경로에도 같은 정책을 쓴다."""
    amount = D(amount)
    c, r = t.at("carry", on), t.at("catchup", on)
    if variant == "carry_on_total_profit":     # 기준수익률·캐치업을 무시하고 누적 이익의 c를 GP가 가져감
        paid_in = _paid_in(st, on)
        total = sum((a for _, a in st.lp_receipts), ZERO) + st.gp_carry + amount
        gp = max(ZERO, c * (total - paid_in) - st.gp_carry)
        gp_c = money(min(gp, amount))
        return {"lp": money(amount - gp_c), "gp_carry": gp_c, "tier1_lp": ZERO, "tier2_catchup": ZERO, "tier3_split": ZERO}
    rest = amount
    a1 = min(rest, _hurdle_need(st, t, on, variant == "hurdle_simple_interest"))
    rest -= a1
    a2 = ZERO
    if variant != "catchup_skipped":
        lp_profit = sum((a for _, a in st.lp_receipts), ZERO) + a1 - _paid_in(st, on)
        if lp_profit > 0:
            # 캐치업 구간 크기 X: GP가 rX, LP가 (1−r)X를 받은 뒤 G + rX = c·(P + X + G)가 되는 X
            x = (c * lp_profit - (1 - c) * st.gp_carry) / (r - c)
            a2 = min(rest, max(ZERO, x))
    rest -= a2
    gp_c = money(r * a2 + c * rest)                 # 운용사 몫을 먼저 센트로 정하고
    return {"tier1_lp": money(a1), "tier2_catchup": money(a2), "tier3_split": money(rest),
            "lp": money(amount - gp_c), "gp_carry": gp_c}   # 나머지를 투자자에게(합계 = 분배 원금)


def commit(st: WState, on: date, alloc: dict):
    st.lp_receipts.append((on, D(alloc["lp"])))
    st.gp_carry += D(alloc["gp_carry"])


CARRY_HYPOTHESES = [
    ("hurdle_simple_interest", "기준수익률을 복리가 아닌 단리로 계산"),
    ("carry_on_total_profit", "기준수익률·캐치업 순서와 무관하게 누적 이익의 성과보수율만큼 청구"),
    ("catchup_skipped", "GP 캐치업 구간을 건너뜀(성과보수 과소 청구)"),
]


def check_carry(t: Terms, dist: dict, checked_separately=frozenset()) -> dict:
    """모델 이력(과거 총분배를 워터폴로 다시 배분)과 실제 지급 이력을 따로 대조하고, 이번 분배를 검증.
    checked_separately: 이번 검토 기간에 따로 검사하는 앞선 분배의 날짜. 이력 표에는 남기되 이력 차이 합계에서는 빼서
    같은 차이를 두 번 세지 않는다(복수 분배, 2026-12 외부 검증 F)."""
    st = WState([(to_date(c["date"]), D(c["amount"])) for c in dist["contributions"]], [])
    history = []
    for p in sorted(dist.get("prior_distributions", []), key=lambda p: p["date"]):
        on = to_date(p["date"])
        a = allocate(st, t, on, p["gross"])
        history.append({"date": p["date"], "gross": p["gross"], "model_gp": str(a["gp_carry"]),
                        "actual_gp": p["gp_paid"], "diff": str(money(D(p["gp_paid"]) - a["gp_carry"])),
                        "checked_separately": p["date"] in checked_separately})
        commit(st, on, a)
    hist_diff = money(sum((D(h["diff"]) for h in history if not h["checked_separately"]), ZERO))
    on = to_date(dist["date"])
    exp = allocate(st, t, on, dist["gross"])
    billed = D(dist["gp_carry_billed"])
    diff = money(billed - exp["gp_carry"])
    tol = tolerance(exp["gp_carry"])
    out = {"date": dist["date"], "gross": dist["gross"], "expected": {k: str(v) for k, v in exp.items()},
           "billed": str(billed), "diff": str(diff), "tolerance": str(money(tol)), "flag": abs(diff) > tol,
           # v3.1(재평가 5절 netting): 과거 분배는 건별로 판정한다. +5만·−5만처럼 순합이 0이어도 개별 차이가 있으면 확인 대상.
           "history": history, "history_gp_diff": str(hist_diff),
           "history_flag": any(abs(D(h["diff"])) > D("1.00") for h in history if not h["checked_separately"]),
           "candidates": [], "status": "ok"}
    if out["flag"]:
        for name, ko in CARRY_HYPOTHESES:
            # 가설은 과거 분배에도 같은 방식으로 적용됐다고 보고 처음부터 다시 돌린다
            s2 = WState(list(st.contributions), [])
            for p in sorted(dist.get("prior_distributions", []), key=lambda p: p["date"]):
                a = allocate(s2, t, to_date(p["date"]), p["gross"], name)
                commit(s2, to_date(p["date"]), a)
            alt = allocate(s2, t, on, dist["gross"], name)
            if abs(alt["gp_carry"] - billed) <= REPLICATE_TOL:
                out["candidates"].append({"hypotheses": [name], "ko": [ko], "clause_keys": ["hurdle", "catchup", "carry"],
                                          "replicated": str(alt["gp_carry"])})
        n = len(out["candidates"])
        out["status"] = "unexplained" if n == 0 else ("explained" if n == 1 else "ambiguous")
    return out


def history_ledger(carries: list) -> dict:
    """검토 기간 여러 분배의 '과거 분배 이력'을 중복 없이 한 장부로 모은다(v3.1, 평가자 보완 ⑥).
    같은 과거 분배(날짜·총액·실제 GP 지급액이 같음)가 여러 분배 보고서에 반복돼도 한 번만 센다.
    이번 기간에 따로 검사한 분배는 넣지 않는다. 같은 과거 분배의 모델값이 계산마다 다르면 conflicts에 남긴다(→ 보류).
    순합(net)은 개별 차이의 합계이며, 절댓값을 더한 '손실액'은 만들지 않는다."""
    seen, conflicts = {}, []
    for c in carries:
        for h in c.get("history", []):
            if h.get("checked_separately"):
                continue
            k = (h["date"], str(D(h["gross"])), str(D(h["actual_gp"])))
            if k in seen:
                if abs(D(seen[k]["model_gp"]) - D(h["model_gp"])) > D("0.01"):
                    conflicts.append(f"{h['date']} 과거 분배의 모델 재계산이 {seen[k]['model_gp']}와 {h['model_gp']}로 다름")
                continue
            seen[k] = {"date": h["date"], "gross": h["gross"], "actual_gp": h["actual_gp"], "model_gp": h["model_gp"],
                       "diff": h["diff"], "flag": abs(D(h["diff"])) > D("1.00"), "listed_with": c["date"]}
    items = sorted(seen.values(), key=lambda x: x["date"])
    return {"items": items, "flagged": [x for x in items if x["flag"]],
            "net": str(money(sum((D(x["diff"]) for x in items), ZERO))) if items else None, "conflicts": conflicts}
