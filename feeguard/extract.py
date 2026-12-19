"""T3 조건 추출 + T6 검증(1·2단계).

추출기 두 가지
  · ClaudeExtractor : Claude API 구조화 출력(tool use). 실제 계약서용. ※ 이 작업 환경에는 API 키가 없어 실제 호출은 미검증
                      LPA는 Claude가 추출. 부속문서(변경계약·사이드레터·통지)는 규칙과 Claude가 각각 읽고 대조(D) — crosscheck.py
  · OfflineExtractor: 규칙 기반. 합성 문체 A·B에 맞춰 작성했다. 문체 C(표 형식, bp 표기)는 일부러 고려하지 않았다(held-out)

검증 (외부 평가 3번: "인용이 원문에 있다는 것만으로는 부족하다")
  1단계 인용 존재 : 인용문이 원문에 실제로 있는가 (공백·따옴표 정규화 후 대조)
  2단계 값 대조   : 인용문 안의 숫자·날짜·단위를 코드가 다시 읽어 추출값과 같은가
                    + 인용문이 그 조건에 관한 문장인가(필수 단서어), 다른 대상(후속 펀드 등) 조항이 아닌가(배제어)
  3단계 적용 조건 : 이 투자자·이 기간에 적용되는 최종 조건인가 → resolve.py
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .docs import Document, HybridIndex
from .terms import FIELD_TYPES

FEE = ("management fee", "annual fee")
POST = ("thereafter", "following the end", "post investment period", "after the investment period", "after the end")
FIELD_SPECS = {
    "commitment": {"q": "Capital Commitment amount committed by the Investor", "cues": [("commitment",)], "type": "money"},
    "initial_closing": {"q": "Initial Closing Date First Closing", "cues": [("initial closing", "first closing")], "type": "date"},
    "investment_period_end": {"q": "Investment Period Commitment Period ending on", "cues": [("investment period", "commitment period")],
                              "deny": ("terminated early upon", "terminate automatically", "ends on the date notified"), "type": "date"},
    "mgmt_rate_ip": {"q": "management fee rate per annum during the Investment Period Commitment Period",
                     "cues": [FEE, ("investment period", "commitment period", "commencement")], "deny": POST, "type": "rate"},
    "mgmt_rate_post": {"q": "Thereafter following the end of the Investment Period management fee rate", "cues": [FEE, POST], "type": "rate"},
    "post_ip_basis": {"q": "Thereafter management fee calculated on Invested Capital", "cues": [FEE, POST], "type": "enum"},
    "day_count": {"q": "accrue daily days elapsed day year", "cues": [("day year", "actual/", "day count")], "type": "int"},
    "offset_pct": {"q": "Portfolio Fees Transaction Fees offset reduce credited against management fee",
                   "cues": [("portfolio fees", "transaction fees")], "type": "rate"},
    "org_cap_pct": {"q": "Organizational Expenses establishment costs maximum cap", "cues": [("organizational expenses", "establishment costs", "formation cost")], "type": "rate"},
    "hurdle": {"q": "preferred return per annum compounded hurdle", "cues": [("preferred return", "hurdle")], "type": "rate"},
    "carry": {"q": "Carried Interest thereafter to the General Partner split", "cues": [("carried interest", "thereafter", "split")], "type": "rate"},
    "catchup": {"q": "General Partner Catch-Up until the General Partner has received", "cues": [("catch-up", "catch up", "secondly")], "type": "rate"},
}
DISTRACTORS = ("successor",)
LPA_FIELDS = list(FIELD_SPECS)


@dataclass
class Extraction:
    field: str
    value: str
    quote: str
    doc_id: str
    section: str
    page: int = 1
    from_date: str | None = None        # 변경계약 시행일 등
    extractor: str = ""
    previous: str | None = None         # 부속문서가 '이전 값 → 새 값'을 함께 적은 경우의 이전 값(기록·검증용, 계산에 쓰지 않음)


# ====================================================================== 값 해석(검증용, 결정적)
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"


def parse_values(kind: str, s: str) -> set:
    """인용문에서 해당 형식의 값을 전부 읽어낸다. 추출값이 이 집합에 있어야 2단계 통과."""
    out = set()
    if kind == "rate":
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)", s, re.I):
            out.add(Decimal(m.group(1)) / 100)
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*bps", s, re.I):
            out.add(Decimal(m.group(1)) / 10000)
        if re.search(r"\b80\s*/\s*20\b", s):
            out |= {Decimal("0.8"), Decimal("0.2")}
    elif kind == "money":
        for m in re.finditer(r"(?:US\$|USD)\s*([\d,]{5,})", s):
            out.add(Decimal(m.group(1).replace(",", "")))
    elif kind == "date":
        for m in re.finditer(r"\d{4}-\d{2}-\d{2}", s):
            out.add(m.group(0))
        for m in re.finditer(rf"({MONTHS}) (\d{{1,2}}), (\d{{4}})", s):
            out.add(datetime.strptime(m.group(0), "%B %d, %Y").date().isoformat())
        for m in re.finditer(rf"(\d{{1,2}}) ({MONTHS}) (\d{{4}})", s):
            out.add(datetime.strptime(m.group(0), "%d %B %Y").date().isoformat())
    elif kind == "int":
        for m in re.finditer(r"(\d{3})-day|Actual/(\d{3})", s):
            out.add(int(m.group(1) or m.group(2)))
    elif kind == "enum":
        # '기준금액' 표현만 인정한다: "on/of (the) (Investor's) (Capital) Commitment(s)" — "Commitment Period"는 기간 이름이라 제외
        if re.search(r"\b(on|of)\s+(the\s+)?(aggregate\s+)?(net\s+)?invested capital", s, re.I):
            out.add("invested_capital")
        if re.search(r"\b(on|of)\s+(the\s+)?([A-Z][A-Za-z]+(?: [A-Z][a-z]+)?'s\s+)?(Capital\s+)?Commitments?\b(?!\s+Period)", s):
            out.add("commitment")
    return out


def _norm(s: str) -> str:
    s = s.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", s).strip().lower()


# ---------------------------------------------------------------------- 요율 변경 표현 (2026-12 외부 검증 E)
_RATE_UNIT = r"(%|percent\b|per cent\b|bps\b)"
_RATE_NUM = r"(\d+(?:\.\d+)?)\s*" + _RATE_UNIT
# "from 2.00% (per annum) to 1.75%"  → 이전 2.00%, 새 1.75%
_FROM_TO = re.compile(r"\bfrom\s+(?:the\s+)?(?:rate\s+of\s+)?" + _RATE_NUM + r"[^.;]*?\bto\s+(?:the\s+rate\s+of\s+)?" + _RATE_NUM, re.I)
# "1.75% per annum, instead of / in place of / replacing / previously 2.00%" → 새 1.75%, 이전 2.00%
_NEW_OLD = re.compile(_RATE_NUM + r"(?:\s+per annum)?\s*,?\s*\(?\s*(?:instead of|in place of|replacing|rather than|previously|formerly|reduced from|increased from)\s+"
                      r"(?:the\s+)?(?:rate\s+of\s+)?" + _RATE_NUM, re.I)


def _to_rate(num: str, unit: str) -> Decimal:
    return Decimal(num) / (Decimal(10000) if unit.lower().startswith("bp") else Decimal(100))


def rate_change(s: str):
    """문장 속 '이전 요율 → 새 요율' 표현을 찾는다. (새 값, 이전 값) 또는 None."""
    pairs = []
    for m in _FROM_TO.finditer(s):
        pairs.append((_to_rate(m.group(3), m.group(4)), _to_rate(m.group(1), m.group(2))))
    for m in _NEW_OLD.finditer(s):
        pairs.append((_to_rate(m.group(1), m.group(2)), _to_rate(m.group(3), m.group(4))))
    pairs = list(dict.fromkeys(pairs))
    return pairs[0] if len(pairs) == 1 else (None if not pairs else "ambiguous")


def target_rate(s: str):
    """부속문서 문장에서 '적용할 요율'을 정한다.
    반환: (새 값 str | None, 이전 값 str | None, 상태)  상태 = ok | none(요율 없음) | ambiguous(판별 불가)
      · 요율 숫자가 1개 → 그 값
      · 여러 개 → '이전 → 새' 표현이 정확히 1쌍이고 그 둘이 문장의 요율 전부일 때만 새 값. 아니면 판별 불가(첫 숫자를 고르지 않는다)"""
    vals = parse_values("rate", s)
    if not vals:
        return None, None, "none"
    if len(vals) == 1:
        return str(next(iter(vals))), None, "ok"
    ch = rate_change(s)
    if ch and ch != "ambiguous" and set(ch) == vals and ch[0] != ch[1]:
        return str(ch[0]), str(ch[1]), "ok"
    return None, None, "ambiguous"


def _sec_key(s: str) -> str:
    s = re.sub(r"\s+", "", str(s or "").lower())
    s = re.sub(r"^(section|clause|§)", "", s)
    s = re.sub(r"(\([a-z0-9]+\))+$", "", s)          # 8.1(b) → 8.1 (하위 항목은 같은 조항에 붙어 있음)
    return s.rstrip(".")


def _section_matches(given: str, actual: str) -> bool:
    g, a = _sec_key(given), _sec_key(actual)
    if not g or not a:
        return False
    return g == a or bool(re.search(r"(^|[^0-9.])" + re.escape(a) + r"$", g))     # 'schedule3,item3.4' ↔ '3.4'


def locate(quote: str, doc: Document) -> list:
    """인용문이 통째로 들어 있는 조항 목록."""
    q = _norm(quote)
    return [c for c in doc.clauses if q and q in _norm(c.text)]


def verify_field(ex: Extraction, doc: Document) -> tuple[bool, list[str]]:
    """1·2단계 검증. (통과 여부, 실패 사유 목록)"""
    why = []
    if not ex or not ex.quote:
        return False, ["추출값 없음"]
    if _norm(ex.quote) not in _norm(doc.text):
        import difflib
        best = max((difflib.SequenceMatcher(None, _norm(ex.quote), _norm(c.text)).ratio() for c in doc.clauses), default=0)
        return False, [f"1단계 실패: 원문에 없는 인용(가장 비슷한 조항과 유사도 {best:.2f})"]
    # 1단계 위치: 인용이 '기록된 조항·페이지'에 실제로 있어야 한다(2026-12 외부 검증 E: 조항 999·페이지 999가 통과하던 문제)
    hits = locate(ex.quote, doc)
    if not doc.clauses:
        why.append("1단계 실패: 문서의 조항 구조를 읽지 못해 인용 위치를 확인할 수 없음")
    elif not hits:
        why.append("1단계 실패: 인용이 한 조항 안에 있지 않아 위치를 확인할 수 없음")
    else:
        if not any(_section_matches(ex.section, c.section) for c in hits):
            why.append(f"1단계 실패: 인용은 원문에 있으나 기록된 조항 '{ex.section or '(없음)'}'이 아님(실제 조항 {', '.join(c.section for c in hits)})")
        if not any(int(ex.page or 0) == c.page for c in hits):
            why.append(f"1단계 실패: 기록된 페이지 {ex.page}에 인용이 없음(실제 {', '.join(str(c.page) for c in hits)}쪽)")
    spec = FIELD_SPECS.get(ex.field)
    kind = FIELD_TYPES.get(ex.field, "rate") if spec is None else spec["type"]
    vals = parse_values(kind, ex.quote)
    v = ex.value
    try:
        target = Decimal(v) if kind in ("rate", "money") else (int(v) if kind == "int" else v)
    except (InvalidOperation, ValueError):          # 모델이 '2%'·'USD 1,500,000'처럼 숫자가 아닌 형식으로 낸 경우
        return False, [f"2단계 실패: 추출값 '{v}'이 숫자 형식이 아님(형식 지시 위반)"]
    if target not in vals:
        why.append(f"2단계 실패: 인용문 속 값 {sorted(map(str, vals)) or '없음'}에 추출값 {v}이 없음")
    if kind == "rate":
        # 같은 문장에 '이전 → 새' 요율이 함께 있을 때 이전 값을 고르면 실패(2026-12 외부 검증 E: 2.00%→1.75%에서 2.00% 선택)
        ch = rate_change(ex.quote)
        if ch == "ambiguous":
            why.append("2단계 실패: 한 문장에 요율 변경 표현이 여러 개라 적용 값을 판별할 수 없음")
        elif ch and target == ch[1] and ch[0] != ch[1]:
            why.append(f"2단계 실패: 변경 전 값 {ch[1]}을 선택함(이 문장의 변경 후 값은 {ch[0]})")
        if ex.previous is not None:
            try:
                prev = Decimal(ex.previous)
            except (InvalidOperation, ValueError):
                prev = None
            if prev is None or prev not in vals or prev == target:
                why.append(f"2단계 실패: 기록한 이전 값 {ex.previous}이 인용문과 맞지 않음")
    low = _norm(ex.quote)
    if spec:
        for group in spec["cues"]:
            if not any(c in low for c in group):
                why.append(f"2단계 실패: 이 조건에 관한 문장이 아님(단서어 {group} 없음)")
        for d in spec.get("deny", ()):
            if d in low:
                why.append(f"2단계 실패: 다른 조건의 문장('{d}' 포함)")
    for d in DISTRACTORS:
        if d in low:
            why.append(f"2단계 실패: 다른 대상(‘{d}’) 조항을 인용")
    return not why, why


# ====================================================================== 오프라인 규칙 추출기
def _sentences(clause_text: str) -> list[str]:
    # "per cent. (2%)"처럼 마침표 뒤에 괄호 숫자가 오면 문장을 자르지 않는다
    parts = re.split(r"(?<=[.;])\s+(?=[A-Z])|\n", clause_text)
    return [p.strip() for p in parts if p.strip()]


def _first_rate(s: str):
    m = re.search(r"\((\d+(?:\.\d+)?)%\)", s) or re.search(r"(\d+(?:\.\d+)?)%\s*per annum", s) or re.search(r"(\d+(?:\.\d+)?)%", s)
    return str(Decimal(m.group(1)) / 100) if m else None


class OfflineExtractor:
    name = "offline-rules(문체 A·B 전용)"

    def _pick(self, field, idx: HybridIndex, rule):
        spec = FIELD_SPECS[field]
        for cl in idx.search(spec["q"], k=6):
            for s in _sentences(cl.text):
                low = s.lower()
                if any(d in low for d in DISTRACTORS):
                    continue
                if not all(any(c in low for c in g) for g in spec["cues"]):
                    continue
                if any(d in low for d in spec.get("deny", ())):
                    continue
                v = rule(s)
                if v is not None:
                    return Extraction(field, str(v), s, cl.doc_id, cl.section, cl.page, extractor=self.name)
        return None

    def extract_lpa(self, doc: Document, idx: HybridIndex, fields=None) -> dict:
        R = {
            "commitment": lambda s: (m := re.search(r"US\$([\d,]+)", s)) and m.group(1).replace(",", ""),
            "initial_closing": lambda s: next(iter(parse_values("date", s)), None),
            "investment_period_end": lambda s: next(iter(parse_values("date", s)), None),
            "mgmt_rate_ip": _first_rate,
            "mgmt_rate_post": _first_rate,
            "post_ip_basis": lambda s: next(iter(parse_values("enum", s)), None),
            "day_count": lambda s: (m := re.search(r"(\d{3})-day", s)) and int(m.group(1)),
            "offset_pct": _first_rate,
            "org_cap_pct": _first_rate,
            "hurdle": lambda s: (m := re.search(r"preferred return of [^(%]*?\(?(\d+(?:\.\d+)?)%", s)) and str(Decimal(m.group(1)) / 100),
            "carry": lambda s: (m := re.search(r"(\d+)% to the General Partner\.?$", s.strip())) and str(Decimal(m.group(1)) / 100),
            "catchup": lambda s: (m := re.search(r"(\d+)%\)? to the General Partner until", s)) and str(Decimal(m.group(1)) / 100),
        }
        return {f: self._pick(f, idx, R[f]) for f in (fields or LPA_FIELDS)}

    # ---- 부속문서(변경계약·사이드레터·통지)는 아래 모듈 함수(rule_*)가 처리한다. 두 추출기가 같은 함수를 호출한다
    #      (ClaudeExtractor는 여기에 Claude 판독과의 대조를 더한다 — D).
    #      (v3에서는 ClaudeExtractor가 이 클래스의 메서드를 빌려 써서 내부 보조 메서드를 못 찾는 오류가 있었다 — 2026-12 재평가 4.5)
    def extract_amendment(self, doc: Document) -> dict:
        return rule_extract_amendment(doc, self.name)

    def extract_side_letter(self, doc: Document) -> dict:
        return rule_extract_side_letter(doc, self.name)

    def extract_notice(self, doc: Document) -> dict:
        return rule_extract_notice(doc, self.name)


# ====================================================================== 부속문서 규칙 처리(두 추출기 공통)
# '관리보수 + 요율 숫자'가 있는 문장은 모두 읽거나, 못 읽으면 unread로 남긴다.
# unread가 하나라도 있으면 resolve.py가 판단 보류(사람 검토)로 만든다 → 못 읽은 변경을 조용히 건너뛰지 않음(2026-12 외부 검증 E)
def _fee_field(low: str, default: str | None):
    if any(p in low for p in POST):
        return "mgmt_rate_post"
    if any(p in low for p in ("investment period", "commitment period")):
        return "mgmt_rate_ip"
    return default


def addendum_changes(doc: Document, default_field: str | None, from_date: str | None, need_date: bool, name: str):
    changes, unread = [], []
    for cl in doc.clauses:
        for s in _sentences(cl.text):
            low = s.lower()
            if "management fee" not in low or not parse_values("rate", s):
                continue
            f = _fee_field(low, default_field)
            new, prev, status = target_rate(s)
            if f is None:
                unread.append({"section": cl.section, "quote": s, "reason": "어느 기간(투자기간 중·후)의 요율인지 판별 불가"})
            elif status != "ok":
                unread.append({"section": cl.section, "quote": s, "reason": "한 문장에 요율이 여러 개이고 변경 전·후를 판별할 수 없음"})
            elif need_date and not from_date:
                unread.append({"section": cl.section, "quote": s, "reason": "시행일을 찾지 못해 적용 시점을 정할 수 없음"})
            else:
                changes.append(Extraction(f, new, s, doc.doc_id, cl.section, cl.page, from_date, name, prev))
    return changes, unread


def rule_extract_amendment(doc: Document, name: str) -> dict:
    eff = re.search(r"Effective Date:\s*(\d{4}-\d{2}-\d{2})", doc.text)
    refs = [int(x) for x in re.findall(r"supplements Amendment No\.\s*(\d+)", doc.text)]
    changes, unread = addendum_changes(doc, None, eff.group(1) if eff else None, True, name)
    return {"effective": eff.group(1) if eff else None, "references": refs, "changes": changes, "unread": unread}


def rule_extract_side_letter(doc: Document, name: str) -> dict:
    to = re.search(r"To:\s*(.+?)\s*\(the \"Investor\"\)", doc.text)
    ch, unread = addendum_changes(doc, "mgmt_rate_ip", None, False, name)
    mfn = bool(re.search(r"most favou?red nation", doc.text, re.I))
    return {"addressee": to.group(1) if to else None, "changes": ch, "mfn": mfn, "unread": unread}


def rule_extract_notice(doc: Document, name: str) -> dict:
    for cl in doc.clauses:
        for s in _sentences(cl.text):
            if "investment period terminated on" in s.lower():
                d = next(iter(parse_values("date", s)), None)
                return {"changes": [Extraction("investment_period_end", d, s, doc.doc_id, cl.section, cl.page, None, name)]}
    return {"changes": []}


class HallucinationInjector(OfflineExtractor):
    """시연용: 첫 시도에서 '투자기간 후 관리보수율'에 원문에 없는 인용을 지어낸다 → 1단계 검증이 잡아내는 장면."""
    name = "offline-rules + 시연용 환각 주입"

    def __init__(self):
        self.fired = False

    def extract_lpa(self, doc, idx, fields=None):
        out = super().extract_lpa(doc, idx, fields)
        if not self.fired and out.get("mgmt_rate_post"):
            self.fired = True
            e = out["mgmt_rate_post"]
            out["mgmt_rate_post"] = Extraction(e.field, "0.0075", "Thereafter, the management fee shall be reduced to 0.75% per annum on Invested Capital.",
                                               e.doc_id, e.section, e.page, extractor=self.name)
        return out


# ====================================================================== Claude 추출기 (실제 계약서용)
SYSTEM_PROMPT = """You extract fee terms from private fund legal documents for an independent fee recalculation.
Rules: (1) Copy each value exactly as written and give a VERBATIM quote of the sentence it comes from, plus its section number.
(2) Never compute or infer. Only normalise notation as each field's value description says (percentages to decimals, amounts to plain digits, dates to YYYY-MM-DD, day basis to an integer, fee basis to its code).
(3) If a term is absent or ambiguous, return null for value and explain in 'note'. (4) Ignore clauses about other funds or other investors."""


class ClaudeExtractor:
    """Anthropic API 구조화 출력. 인용·값은 위 verify_field로 다시 검증되므로 모델이 지어낸 값은 통과하지 못한다."""

    def __init__(self, model: str = "claude-sonnet-5-5", api_key: str | None = None):
        import anthropic
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model
        self.name = f"claude:{model}"

    # 항목 형식별 값 표기 규칙. 모델이 '숫자'를 바꾸지는 않고 '표기'만 맞추도록 한다(값의 진위는 verify_field가 원문 인용으로 다시 확인).
    VALUE_FORMAT = {
        "money": {"description": "Plain number, digits only: no currency symbol, no commas (e.g. EUR 75,500,000 -> 75500000)."},
        "rate": {"description": "Decimal fraction (2.00% -> 0.02, 175 bps -> 0.0175, 100% -> 1)."},
        "date": {"description": "Date as YYYY-MM-DD."},
        "int": {"description": "Integer number of days in the year basis only (365-day year -> 365, Actual/360 -> 360)."},
        "enum": {"description": "Fee basis code: invested_capital or commitment.", "enum": ["invested_capital", "commitment", None]},
    }

    def _tool(self, keys):
        def item(k):
            value = {"type": ["string", "null"], **self.VALUE_FORMAT[FIELD_SPECS[k]["type"]]}
            return {"type": "object", "properties": {"value": value, "quote": {"type": ["string", "null"]},
                                                     "section": {"type": ["string", "null"]}, "note": {"type": "string"}},
                    "required": ["value", "quote", "section"]}
        return {"name": "record_fee_terms", "description": "Record extracted fee terms with verbatim quotes",
                "input_schema": {"type": "object", "properties": {k: item(k) for k in keys}, "required": list(keys)}}

    def extract_lpa(self, doc: Document, idx: HybridIndex, fields=None) -> dict:
        keys = fields or LPA_FIELDS
        ctx, seen = [], set()
        for k in keys:                                    # 필드별 검색 결과 조항만 모델에 보낸다(비용·집중)
            for cl in idx.search(FIELD_SPECS[k]["q"], k=4):
                if cl.section not in seen:
                    seen.add(cl.section)
                    ctx.append(f"[{cl.section} | p.{cl.page}]\n{cl.text}")
        user = ("Fields: " + json.dumps({k: FIELD_SPECS[k]["q"] for k in keys}) + "\n\nClauses:\n\n" + "\n\n".join(ctx)
                + "\n\nCall the record_fee_terms tool exactly once with all fields.")
        msg = self.client.messages.create(model=self.model, max_tokens=2000, system=SYSTEM_PROMPT,
                                          tools=[self._tool(keys)], tool_choice={"type": "auto"},   # 일부 모델은 강제 지정(type=tool/any)을 지원하지 않는다
                                          messages=[{"role": "user", "content": user}])
        inp = next((c.input for c in msg.content if c.type == "tool_use"), None)
        if inp is None:
            raise RuntimeError("모델이 record_fee_terms 도구를 호출하지 않았습니다(응답 형식 오류)")
        out = {}
        for k in keys:
            r = inp.get(k) or {}
            if r.get("value") is None:
                out[k] = None
                continue
            quote, section = r.get("quote") or "", r.get("section") or ""
            # 모델은 페이지를 주지 않는다 → 인용이 실제로 있는 조항의 페이지를 기록한다(못 찾으면 0 → 검증 1단계에서 실패).
            # 조항 번호는 모델이 준 값을 그대로 두어 verify_field가 실제 위치와 대조하게 한다.
            hits = [c for c in locate(quote, doc) if _section_matches(section, c.section)] or locate(quote, doc)
            out[k] = Extraction(k, str(r["value"]), quote, doc.doc_id, section, hits[0].page if hits else 0, extractor=self.name)
        return out

    # ---- 부속문서(변경계약·사이드레터·통지): 규칙과 Claude가 각각 읽고 대조한다(D, 2026-12-18. 12-10 '보류' 결정은 취소됨).
    #      조건표에 들어가는 값·인용·추출기 이름은 규칙 판독 그대로(ADDENDUM_NAME). 두 판독이 같을 때만 진행하므로 같은 값이다.
    #      Claude 판독과 대조 결과는 'crosscheck' 기록(JSON 값만)으로 덧붙이고, 같지 않으면 resolve.py가 판단 보류(llm_crosscheck)를 만든다.
    #      Claude 호출 실패·답 형식 오류도 보류(조용히 규칙 결과만으로 진행하지 않음). 상세: crosscheck.py
    ADDENDUM_NAME = OfflineExtractor.name

    def _ask_addendum(self, kind: str, doc: Document):
        """반환 (도구 답 사전 | None, 실패 사유 | None). 예외를 밖으로 내지 않는다(실패는 대조 기록에 남겨 보류)."""
        from .crosscheck import ADDENDUM_SYSTEM, TOOLS, user_message
        tool = TOOLS[kind]
        try:
            msg = self.client.messages.create(model=self.model, max_tokens=2000, system=ADDENDUM_SYSTEM, tools=[tool],
                                              tool_choice={"type": "auto"}, messages=[{"role": "user", "content": user_message(kind, doc)}])
        except Exception as e:                                   # 네트워크·인증·한도 등. 메시지는 앞부분만 남긴다
            return None, f"Claude 호출 실패({type(e).__name__}: {str(e)[:200]})"
        inp = next((c.input for c in (getattr(msg, "content", None) or [])
                    if getattr(c, "type", None) == "tool_use" and getattr(c, "name", tool["name"]) == tool["name"]), None)
        if inp is None:
            return None, f"Claude 답 형식 오류: {tool['name']} 도구를 호출하지 않음"
        return inp, None

    def _with_crosscheck(self, kind: str, doc: Document, rule: dict) -> dict:
        from .crosscheck import build
        inp, err = self._ask_addendum(kind, doc)
        return {**rule, "crosscheck": build(kind, doc, rule, inp, err, self.name)}

    def extract_amendment(self, doc: Document) -> dict:
        return self._with_crosscheck("amendment", doc, rule_extract_amendment(doc, self.ADDENDUM_NAME))

    def extract_side_letter(self, doc: Document) -> dict:
        return self._with_crosscheck("side_letter", doc, rule_extract_side_letter(doc, self.ADDENDUM_NAME))

    def extract_notice(self, doc: Document) -> dict:
        return self._with_crosscheck("notice", doc, rule_extract_notice(doc, self.ADDENDUM_NAME))


def as_dict(e: Extraction | None):
    return asdict(e) if e else None
