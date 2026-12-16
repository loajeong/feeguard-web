"""금액·날짜 공통 도구. 모든 금액은 Decimal(10진수 정확 계산)로 다룬다."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, getcontext

getcontext().prec = 34
D = Decimal
ZERO = D("0")
CENT = D("0.01")


def money(x) -> Decimal:
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def to_date(x) -> date | None:
    if x is None or isinstance(x, date):
        return x
    return date.fromisoformat(str(x))


def days(start: date, end: date):
    """start~end(양끝 포함) 날짜를 하루씩 돌려준다."""
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def tolerance(expected) -> Decimal:
    """'확인 필요' 판정용 허용오차: 1달러 또는 재계산액의 0.01% 중 큰 값 (반올림·소수점 차이 흡수)."""
    return max(D("1.00"), abs(D(expected)) * D("0.0001"))


REPLICATE_TOL = D("0.05")   # 원인 가설이 청구액을 '재현'했다고 볼 오차: 5센트 (반올림만 허용)


def usd(x) -> str:
    x = money(x)
    sign = "-" if x < 0 else ""
    return f"{sign}US${abs(x):,.2f}"


def amount_text(x, state: str = "checked") -> str:
    """금액 표시 3상태(v3.1, 평가자 보완 ⑨): 계산한 결과(0이면 US$0.00) / 해당 없음(검사 대상 없음) / 미검증(대상은 있으나 판정 못 함).
    값이 없는(None) 것을 0.00으로 바꿔 보여 주지 않는다."""
    if state == "unverified":
        return "미검증"
    if state == "none" or x is None:
        return "해당 없음"
    return usd(x)
