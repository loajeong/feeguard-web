"""독립 정답 계산기 (정답 테스트 전용).

외부 평가 5번 지적: "정답을 만든 생성기가 검증 대상 waterfall()을 그대로 썼다."
→ 이 파일은 계산 엔진(calc.py, terms.py)을 전혀 import하지 않고, 같은 계약 조건을 '다른 방식'으로 계산한다.
   · 관리보수: 하루씩 더하지 않고, 기준·요율이 일정한 구간으로 나눠 '구간 금액 = 기준×요율×일수÷연일수'로 계산
   · 조건 적용: 문서 계층(LPA·변경계약·사이드레터·통지)을 직접 해석
   · 워터폴: 기준수익 계정을 사건마다 굴려 가는(roll-forward) 방식 + 캐치업 크기는 이분법으로 수치 탐색
   · 운용사 오류: 엔진의 진단 가설 코드를 쓰지 않고 이 파일에서 따로 구현
두 구현이 같은 숫자를 내면 '한쪽 구현 실수가 정답과 함께 숨는' 위험이 줄어든다.
(한계: 오류 '유형 목록'은 두 구현이 공유한다. 목록 밖 오류는 out_of_rule로 따로 시험한다.)
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

Q = Decimal


def r2(x) -> Decimal:
    return Q(x).quantize(Q("0.01"), rounding=ROUND_HALF_UP)


def d_(x):
    return x if isinstance(x, date) else date.fromisoformat(x)


# ------------------------------------------------------------------ 조건 해석 (oracle 버전)
def rate_on(o: dict, which: str, day: date, gp_view: set) -> Decimal:
    """which: 'ip' | 'post'. 사이드레터 > 변경계약(시행일 최신) > LPA."""
    if which == "post" and "rate_step_missed" in gp_view:
        which = "ip"
    key = f"rate_{which}"
    if o.get("side_letter", {}).get(key) is not None and "side_letter_ignored" not in gp_view:
        return Q(o["side_letter"][key])
    val = Q(o[key])
    if "amendment_ignored" not in gp_view:
        latest = None
        for a in o.get("amendments", []):
            if a["field"] == key and d_(a["effective"]) <= day and (latest is None or d_(a["effective"]) >= latest[0]):
                latest = (d_(a["effective"]), Q(a["value"]))
        if latest:
            val = latest[1]
    if "rate_typo" in gp_view and which == "ip":
        val += Q("0.0005")
    return val


def ip_end(o: dict, gp_view: set) -> date:
    if o.get("key_person_date") and "key_person_ignored" not in gp_view:
        return d_(o["key_person_date"])
    return d_(o["ip_end"])


def commitment(o: dict, gp_view: set) -> Decimal:
    c = Q(o["commitment"])
    return c * Q("1.1") if "commitment_overstated" in gp_view else c


def _ic_breaks(q: dict, gp_view: set):
    """(날짜, 그날부터의 투자잔액) 목록."""
    pts = [(d_(q["start"]), Q(q["ic_open"]))]
    if "invested_capital_stale" not in gp_view:
        level = Q(q["ic_open"])
        for ev in sorted(q.get("ic_events", []), key=lambda e: e["date"]):
            level += Q(ev["amount"])
            pts.append((d_(ev["date"]), level))
    return pts


def mgmt_fee(o: dict, q: dict, gp_view: set = frozenset()) -> Decimal:
    start, end = d_(q["start"]), d_(q["end"])
    dc = Q(360 if "day_count_360" in gp_view else o["day_count"])
    basis_kind = "commitment" if "basis_switch_missed" in gp_view else o["post_ip_basis"]
    ipe = ip_end(o, gp_view)
    # 구간 경계: 분기 시작, 투자기간 종료 다음날, 변경계약 시행일, 투자잔액 변동일
    cuts = {start, end + timedelta(days=1)}
    if start <= ipe < end:
        cuts.add(ipe + timedelta(days=1))
    for a in o.get("amendments", []):
        if start < d_(a["effective"]) <= end:
            cuts.add(d_(a["effective"]))
    ic_pts = _ic_breaks(q, gp_view)
    for dd, _ in ic_pts:
        if start < dd <= end:
            cuts.add(dd)
    cuts = sorted(cuts)
    total = Q(0)
    for a, b in zip(cuts, cuts[1:]):           # 구간 [a, b)
        n = (b - a).days
        if a <= ipe:
            basis, rate = commitment(o, gp_view), rate_on(o, "ip", a, gp_view)
        else:
            if basis_kind == "invested_capital":
                basis = [lvl for dd, lvl in ic_pts if dd <= a][-1]
            else:
                basis = commitment(o, gp_view)
            rate = rate_on(o, "post", a, gp_view)
        total += basis * rate * n / dc
    if "unexplained_charge" in gp_view:
        total += Q(q.get("_unexplained", "44000"))
    return r2(total)


def quarter(o: dict, q: dict, opening_cf, gp_view: set = frozenset()) -> dict:
    gross = mgmt_fee(o, q, gp_view)
    off = Q(o["offset_pct"])
    for alt in ("50", "80", "100"):
        if f"offset_rate_{alt}" in gp_view:
            off = Q(alt) / 100
    if "offset_missed" in gp_view:
        off = Q(0)
    credit = r2(Q(q.get("portfolio_fees", 0)) * off)
    org = Q(0)
    if "org_excess_not_reduced" not in gp_view:
        cap = Q(o["commitment"]) * Q(o["org_cap_pct"])
        before = Q(q.get("org_expenses_cum_before", 0))
        after = before + Q(q.get("org_expenses", 0))
        over_after = after - cap if after > cap else Q(0)
        over_before = before - cap if before > cap else Q(0)
        org = r2(over_after - over_before)
    cf_open = Q(0) if "carryforward_dropped" in gp_view else Q(opening_cf)
    avail = r2(cf_open + credit + org)
    applied = gross if gross < avail else avail
    return {"gross_fee": gross, "offset_credit": credit, "org_credit": org, "cf_open": r2(cf_open),
            "available": avail, "offset_applied": r2(applied), "net_fee": r2(gross - applied),
            "cf_end": r2(avail - applied)}


# ------------------------------------------------------------------ 워터폴 (roll-forward + 이분법)
def _years(a: date, b: date) -> Decimal:
    return Q((b - a).days) / Q(365)


class Ledger:
    """기준수익 계정(hurdle account)을 사건마다 굴려 가는 방식."""

    def __init__(self, o, contributions, simple=False):
        self.o, self.simple = o, simple
        self.events = sorted([(d_(c["date"]), Q(c["amount"]), "in") for c in contributions])
        self.lp_in, self.lp_out, self.gp = Q(0), Q(0), Q(0)
        self.lp_rcpts = []

    def hurdle_balance(self, on: date) -> Decimal:
        h = Q(self.o["hurdle"])
        evs = sorted(self.events + [(d, a, "out") for d, a in self.lp_rcpts])
        if self.simple:   # 단리: 각 현금흐름에 h·경과연수를 곱해 더함 (굴리지 않음)
            bal = Q(0)
            for dd, a, k in evs:
                if dd <= on:
                    g = a * (1 + h * _years(dd, on))
                    bal += g if k == "in" else -g
            return max(Q(0), bal)
        bal, last = Q(0), None
        for dd, a, k in evs:
            if dd > on:
                continue
            if last is not None:
                bal *= (1 + h) ** _years(last, dd)
            bal += a if k == "in" else -a
            last = dd
        if last is not None:
            bal *= (1 + h) ** _years(last, on)
        return max(Q(0), bal)

    def split(self, on: date, amount, mode: str | None = None) -> tuple[Decimal, Decimal]:
        amount = Q(amount)
        c, r = Q(self.o["carry"]), Q(self.o["catchup"])
        paid_in = sum(a for dd, a, _ in self.events if dd <= on)      # 분배일 뒤의 납입은 제외(2026-12 외부 검증 F)
        lp_recv = sum(a for _, a in self.lp_rcpts)
        if mode == "carry_on_total_profit":
            gp = c * (lp_recv + self.gp + amount - paid_in) - self.gp
            gp = min(max(Q(0), gp), amount)
            return amount - gp, gp
        need = self.hurdle_balance(on)
        t1 = min(amount, need)
        rest = amount - t1
        t2 = Q(0)
        if mode != "catchup_skipped":
            profit = lp_recv + t1 - paid_in
            if profit > 0 and rest > 0:
                # 이분법: GP 누계가 전체 이익의 c가 되는 캐치업 크기 x를 찾는다
                def gap(x):
                    gp_tot = self.gp + r * x
                    return gp_tot - c * (profit + (1 - r) * x + gp_tot)
                lo, hi = Q(0), rest
                if gap(hi) <= 0:
                    t2 = rest
                elif gap(lo) < 0:
                    for _ in range(200):
                        mid = (lo + hi) / 2
                        if gap(mid) < 0:
                            lo = mid
                        else:
                            hi = mid
                    t2 = hi
        rest -= t2
        gp = r * t2 + c * rest
        return amount - gp, gp

    def book(self, on: date, lp, gp):
        self.lp_rcpts.append((on, Q(lp)))
        self.gp += Q(gp)


def carry(o: dict, contributions, prior: list, on, gross, mode=None) -> dict:
    """prior: [(date, gross)]. 반환: 이번 분배의 GP 성과보수와 과거 분배별 GP·LP 몫(장부에 기록한 값).
    잔액 배정 정책(v3.4 항목 3, 제품 계산기와 정책만 공유하고 구현은 독립): 운용사 몫을 먼저 센트로 반올림하고
    투자자 몫 = 분배 원금 − 운용사 몫. 이번 분배와 과거 분배 장부 반영에 같은 정책을 쓴다(과거 분배를 따로 반올림하던 문제)."""
    led = Ledger(o, contributions, simple=(mode == "hurdle_simple_interest"))
    hist, hist_lp = [], []
    for pd, pg in prior:
        _, gp = led.split(d_(pd), pg, mode)
        gp_c = r2(gp)
        lp_c = r2(Q(pg) - gp_c)
        hist.append(gp_c)
        hist_lp.append(lp_c)
        led.book(d_(pd), lp_c, gp_c)
    lp, gp = led.split(d_(on), gross, mode)
    return {"gp_carry": r2(gp), "lp": r2(Q(gross) - r2(gp)), "history_gp": hist, "history_lp": hist_lp}
