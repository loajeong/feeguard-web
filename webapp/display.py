"""화면 표시용 숫자·기호 바꾸기 (streamlit을 쓰지 않는다 → .venv_check로 시험).

보여 줄 때만 바꾼다. 저장된 값·내려받는 파일·feeguard 코드는 그대로 둔다.
  · 금액: 1972602.74 → 1,972,602.74
  · 비율: 요율 이름 뒤 숫자, 또는 '사이드레터 §1의 0.0175가 우선 적용'(같은 줄에 요율 이름이 있을 때) → 1.75%
  · 물결표(~): 마크다운이 한 줄의 ~ 두 개 사이를 취소선으로 그리므로 \\~로 바꾼다
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from feeguard.terms import FIELD_KO, FIELD_TYPES

_MONEY = re.compile(r"(?<![\d.,\-])(-?)(\d{4,})\.(\d{2})(?![\d])")
_RATE_WORDS = "|".join(sorted((re.escape(FIELD_KO[k]) for k, t in FIELD_TYPES.items() if t == "rate"), key=len, reverse=True))
_RATE = re.compile(rf"({_RATE_WORDS}|요율|보수율)(\s*[:=]?\s*)(\d*\.\d+|\d+)(?![\d%.])")
_HAS_RATE_WORD = re.compile(rf"{_RATE_WORDS}|요율|보수율")
# resolve.py의 적용 조건 결정 메모: '… 이 투자자에게는 사이드레터 §1의 0.0175가 우선 적용'
_SIDE_VALUE = re.compile(r"(사이드레터 §[^\s의]+의 )(\d*\.\d+)(가 우선 적용)")


def money(v) -> str:
    try:
        return f"{Decimal(str(v)):,.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return "" if v is None else str(v)


def pct(v) -> str:
    try:
        d = Decimal(str(v)) * 100
    except (InvalidOperation, ValueError, TypeError):
        return "" if v is None else str(v)
    return f"{d:.4f}".rstrip("0").rstrip(".") + "%"


def field_value(f, v) -> str:
    t = FIELD_TYPES.get(f)
    return pct(v) if t == "rate" else money(v) if t == "money" else ("" if v is None else str(v))


def _line(s: str) -> str:
    rate_line = bool(_HAS_RATE_WORD.search(s))
    s = _MONEY.sub(lambda m: m.group(1) + f"{int(m.group(2)):,}.{m.group(3)}", s)
    s = _RATE.sub(lambda m: m.group(1) + m.group(2) + pct(m.group(3)), s)
    if rate_line:
        s = _SIDE_VALUE.sub(lambda m: m.group(1) + pct(m.group(2)) + m.group(3), s)
    return s


def show(text) -> str:
    """화면(마크다운)에 보일 문장: 금액 쉼표, 비율 %, 물결표 이스케이프."""
    s = "" if text is None else str(text)
    s = "\n".join(_line(x) for x in s.split("\n"))
    return s.replace("\\~", "~").replace("~", "\\~")
