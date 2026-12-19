"""T6 검증 3단계: 적용 조건 결정 (외부 평가 3·6번).

인용이 원문에 있고 값도 맞게 옮겼더라도, 그 값이 '이 투자자·이 기간'에 적용되는 최종 조건이 아닐 수 있다.
  예) LPA §8.1(a) 2.00%를 정확히 인용 → 그러나 이 투자자 사이드레터에 1.75%가 있으면 1.75%가 적용
이 모듈은 문서 계층과 시행일로 조건표 타임라인을 만들고, 판단할 근거가 부족하면 '판단 보류'(blocker)를 낸다.

우선순위(사람 수정 > 통지 > 사이드레터 > 변경계약(시행일 최신) > LPA)는 terms.Terms.at()이 적용한다.
blocker가 하나라도 있으면 사람이 해소하기 전에는 계산하지 않는다.
"""
from __future__ import annotations

import re
from pathlib import Path
from decimal import Decimal

from .terms import FIELD_KO, show_value

import os

# 검증 대상 투자자 이름(소문자 부분 일치). 다른 고객은 환경변수 FEEGUARD_INVESTOR 또는 CLI --investor로 바꾼다(2026-12 외부 검증 D).
LP_NAME_KEY = "korea investment corporation"


def investor_key() -> str:
    """실행을 '시작할 때' 검증 대상 투자자를 정하는 데만 쓴다. 시작 뒤에는 실행 상태의 investor를 쓴다(v3.2:
    별도 명령으로 승인할 때 환경변수가 없어 승인 기록의 투자자가 기본값으로 바뀌던 문제 — 2026-12-12 재평가 결함 2)."""
    return (os.environ.get("FEEGUARD_INVESTOR") or LP_NAME_KEY).strip().lower()


# v3.4(항목 1): 이름 끝의 괄호를 '일괄' 지우지 않는다. v3.3까지는 'North LP (Class A)'와 'North LP (Class B)'가 둘 다
# 'north lp'가 되어, B의 보고서에 A 전용 서신이 적용됐다(외부 평가 F07 반례).
# 생략해도 되는 표기는 뜻이 확인된 것만 허용 목록에 둔다.
#   '(synthetic test investor)': synth.LP_NAME이 붙이는 합성 시험 주석. 같은 합성 문서가 첫 줄에서
#   'SYNTHETIC TEST DOCUMENT'라고 밝히며, 투자자·클래스를 구별하는 뜻이 없다.
IGNORABLE_ANNOTATIONS = ("synthetic test investor",)
_CLASS = re.compile(r"^class\s+([a-z0-9][a-z0-9\-]*)$")


def party_of(name: str) -> dict:
    """이름 → 투자자 ID·클래스 ID·그 밖의 괄호 표기. 예: 'North LP (Class B)' → investor_id 'north lp', class_id 'b'.
    끝의 괄호를 하나씩 떼어 보며: 허용 목록 주석은 버리고, '(Class X)'는 클래스 ID로, 나머지는 qualifiers로 남긴다."""
    s = " ".join(str(name or "").lower().split())
    class_id, quals = None, []
    while True:
        m = re.search(r"\s*\(([^()]*)\)\s*$", s)
        if not m:
            break
        inner = " ".join(m.group(1).split())
        s = s[:m.start()].rstrip()
        c = _CLASS.match(inner)
        if inner in IGNORABLE_ANNOTATIONS:
            continue
        if c and class_id is None:
            class_id = c.group(1)
        else:
            quals.insert(0, inner)
    return {"investor_id": s, "class_id": class_id, "qualifiers": quals}


def match_party(name: str, target: str) -> str:
    """문서에 적힌 이름이 검토 대상과 같은 투자자·클래스인가: same / different / unclear.
    unclear = 원문만으로는 귀속을 정할 수 없음(한쪽만 클래스 표기, 뜻을 모르는 괄호 표기가 다름) → 검토 요청."""
    a, b = party_of(name), party_of(target)
    if not a["investor_id"] or not b["investor_id"] or a["investor_id"] != b["investor_id"]:
        return "different"
    if a["class_id"] and b["class_id"] and a["class_id"] != b["class_id"]:
        return "different"
    if a["class_id"] != b["class_id"] or a["qualifiers"] != b["qualifiers"]:
        return "unclear"
    return "same"


def party_label(name: str) -> str:
    p = party_of(name)
    return p["investor_id"] + (f" (Class {p['class_id'].upper()})" if p["class_id"] else "") + "".join(f" ({q})" for q in p["qualifiers"])


def same_investor(name: str, key: str) -> bool:
    """투자자 이름은 '정확히' 같아야 한다(v3.2). v3.1까지는 포함 여부로 비교해 'North LP-10'이 'North LP-100'과 같다고 봤다.
    v3.4: 투자자 ID와 클래스 ID를 따로 비교한다(match_party가 same일 때만 같음)."""
    return bool(key) and match_party(name, key) == "same"


def has_token(text: str, token: str) -> bool:
    """식별자·이름이 글 안에 '낱말 경계를 지켜' 들어 있는지. F16은 F160 안에서, North LP-10은 North LP-100 안에서 찾지 않는다."""
    return bool(token) and re.search(r"(?<![\w\-])" + re.escape(token.lower()) + r"(?![\w\-])", str(text or "").lower()) is not None

# 계산에 영향을 주는 조항 개념 목록: 처리 상태를 정해 두고, 처리하지 않는 개념을 발견하면 알린다
CONCEPTS = [
    ("key_person", r"key person", "키맨 조항"),
    ("clawback", r"clawback|return any carried interest|restore any excess carried", "클로백(성과보수 반환)"),
    ("org_expenses", r"organizational expenses|establishment costs|formation cost", "설립비용 한도"),
    ("side_letter_clause", r"side letter", "사이드레터 우선 조항"),
    ("successor", r"successor", "후속 펀드 보수 조항"),
    ("mfn", r"most favou?red nation", "최혜 투자자(MFN) 조항"),
    ("fee_waiver", r"fee waiver|waive (all|any part of) the management fee", "관리보수 면제(웨이버)"),
    ("excused", r"excused (investor|limited partner)", "투자 제외권(Excuse)"),
]


def _sec(s):
    return s if s.startswith("Section") else f"§{s}"


# ---- v3.4 항목 3: 값 제약(조건표 작성 단계와 승인 단계가 같은 식을 쓴다)
RANGE_FIELDS = ("mgmt_rate_ip", "mgmt_rate_post", "offset_pct", "hurdle", "carry", "catchup", "org_cap_pct")


def _range_limit(f):
    return Decimal("1") if f in ("offset_pct", "catchup") else (Decimal("0.05") if f.startswith("mgmt") else Decimal("0.5"))


def value_constraints(values: dict) -> list[dict]:
    """한 시점에 함께 쓰이는 값들의 제약 위반 목록. values: {필드: 값}(없는 필드·None은 검사하지 않음).
    - 요율 범위(0~한도) · 캐치업 비율 > 성과보수율(같거나 작으면 지원 산식의 분모가 0 이하 → 성립 불가) · 연 일수 360/365"""
    out = []
    for f in RANGE_FIELDS:
        if values.get(f) is None:
            continue
        v, lim = Decimal(str(values[f])), _range_limit(f)
        if not (Decimal(0) <= v <= lim):
            out.append({"fields": [f], "message": f"{FIELD_KO[f]} {v}가 정상 범위(0~{lim}) 밖"})
    if values.get("catchup") is not None and values.get("carry") is not None:
        cu, ca = Decimal(str(values["catchup"])), Decimal(str(values["carry"]))
        if cu <= ca:
            out.append({"fields": ["catchup", "carry"], "message": f"캐치업 비율({cu})이 성과보수율({ca}) 이하 — 워터폴 산식상 성립 불가"})
    dc = values.get("day_count")
    if dc and str(dc) not in ("360", "365"):
        out.append({"fields": ["day_count"], "message": f"연 일수 {dc}는 지원하지 않음(360·365만 지원)"})
    return out


# ---- v3.4 항목 3: 반올림·잔액 배정 조항. 이 도구의 정책(운용사 몫을 먼저 센트로 반올림, 나머지를 투자자에게)과 다를 수 있으므로
#      조항이 있으면 내용을 판독하지 않고 보류한다. 반올림이 분명한 표현만 잡고, remainder·residual은 같은 문장에 cent·fraction이 있을 때만.
_PER_CENT = re.compile(r"\bper\s+cent\b\.?", re.I)
_ROUNDING = re.compile(r"\brounded\b|\brounding\b|\bnearest\s+(whole\s+)?cents?\b|\bfractions?\s+of\s+a\s+cent\b", re.I)
_REMAINDER = re.compile(r"\b(remainder|residual)s?\b", re.I)
_CENT = re.compile(r"\b(cents?|fractions?)\b", re.I)


def is_rounding_clause(text: str) -> bool:
    """반올림·잔액 배정 조항인지. 'per cent'·'per cent.'은 먼저 'percent'로 바꿔 영국식 표기의 cent에 걸리지 않게 한다."""
    t = _PER_CENT.sub("percent", str(text or ""))
    if _ROUNDING.search(t):
        return True
    return any(_REMAINDER.search(s) and _CENT.search(s) for s in re.split(r"(?<=[.;:])\s+", t))


def _issue(level, concept, msg, doc=None, section=None, **extra):
    return {"id": f"{concept}:{doc or ''}:{section or ''}", "level": level, "concept": concept, "message": msg,
            "doc": doc, "section": section, **extra}


def _addendum_unread(issues: list, d, x: dict):
    """부속문서에서 관리보수 요율 문장을 읽지 못했거나(unread) 검증에서 버린(dropped) 경우 → 판단 보류.
    사람이 해당 요율을 직접 입력(수정)하거나, 그 문장이 보수를 바꾸지 않는다는 판단을 근거와 함께 남겨야 계산한다."""
    seen = set()
    for u in list(x.get("unread", [])) + list(x.get("dropped", [])):
        if u["section"] in seen:
            continue
        seen.add(u["section"])
        issues.append(_issue("blocker", "addendum_unread",
                             f"{d.doc_id} {_sec(str(u['section']))}의 관리보수 요율 문장을 확정하지 못함({u['reason']}): \"{u['quote'][:90]}\" "
                             "→ 요율을 직접 입력하거나 보수 변경이 아님을 근거와 함께 기록해야 계산", d.doc_id, str(u["section"]),
                             fields=["mgmt_rate_ip", "mgmt_rate_post"]))


def _crosscheck_issue(issues: list, notes: list, d, x: dict):
    """D: Claude 경로에서만 붙는 '규칙 판독 ↔ Claude 판독' 대조 기록(crosscheck)을 본다. 기록이 없으면(규칙 추출기 실행) 아무것도 하지 않는다.
    같음 → 메모 한 줄. 그 밖(다름·한쪽만 읽음·원문에 없는 인용·호출 실패·형식 오류) → 판단 보류. 메모로는 풀 수 없고(resolvable=False),
    걸린 요율(fields)을 원문을 보고 근거와 함께 직접 입력하면 풀린다. 호출 실패·형식 오류는 fields가 없어 다시 실행해야 한다."""
    cc = x.get("crosscheck")
    if not cc:
        return
    from .crosscheck import agree_note, issue_message
    if cc["status"] == "agree":
        notes.append(agree_note(d.doc_id, cc))
        return
    issues.append(_issue("blocker", "llm_crosscheck", issue_message(d.doc_id, cc), d.doc_id, fields=cc.get("fields"), resolvable=False,
                         crosscheck={k: cc.get(k) for k in ("reader", "status", "diffs", "rejected", "proposals", "error")}))


# ---- 부속문서 귀속(2026-12 재평가 5절, 평가자 보완 ⑤A): 머리말의 펀드 식별자로 '이 펀드의 문서인가'를 확인한다.
#      머리말 = 문서 첫머리에서 첫 번호 조항·첫 본문 문장이 나오기 전까지(최대 6줄). 본문 속 다른 펀드 언급은 보지 않는다.
_HEADER_ID = re.compile(r"\(Fund(?:\s+reference)?\s+([A-Za-z0-9][A-Za-z0-9_\-]*)\)|Fund\s+ID:\s*([A-Za-z0-9][A-Za-z0-9_\-]*)"
                        r"|Deed\s+no\.\s*([A-Za-z0-9][A-Za-z0-9_\-]*)", re.I)
_NUMBERED = re.compile(r"^(Section\s+\d|\d+(\.\d+)*\.?\s)", re.I)


def doc_header(path) -> list[str]:
    from .docs import _lines_with_pages
    out = []
    for _, ln in _lines_with_pages(Path(path)):
        ln = ln.strip()
        if not ln:
            continue
        if _NUMBERED.match(ln) or ln.endswith(".") or len(out) >= 6:
            break
        out.append(ln)
    return out


def header_fund_ids(path) -> set:
    return {next(g for g in m.groups() if g).upper() for ln in doc_header(path) for m in _HEADER_ID.finditer(ln)}


def attribution(docs: list, fund_ref: str | None) -> tuple[list[str], list[dict]]:
    """반환: (중단 사유 목록, 판단 보류 목록). 부속문서(변경계약·사이드레터·통지)만 본다.
    머리말 ID가 하나이고 계약서와 다름 → 중단 / ID 없음·여러 개·기준 ID 없음 → 귀속 확인 보류."""
    stop, hold = [], []
    for d in docs:
        if d.kind not in ("amendment", "side_letter", "notice"):
            continue
        ids = header_fund_ids(d.path)
        if fund_ref and len(ids) == 1 and ids != {fund_ref.upper()}:
            stop.append(f"{d.doc_id}: 머리말의 펀드 표기 {next(iter(ids))} ≠ 계약서 {fund_ref} → 다른 펀드의 문서")
        elif not ids or len(ids) > 1 or not fund_ref:
            why = ("머리말에 펀드 식별자가 없음" if not ids else f"머리말에 펀드 식별자가 여러 개({', '.join(sorted(ids))})" if len(ids) > 1
                   else "기준이 될 LPA 펀드 식별자가 없음")
            hold.append(_issue("blocker", "attribution", f"{d.doc_id}: {why} → 이 펀드의 문서인지 확인할 수 없어 계산 보류"
                               "(승인자가 귀속을 확인한 근거를 기록하면 진행)", d.doc_id))
    return stop, hold


def _distribution_history(issues: list, notes: list, statements: list):
    """검토 기간에 분배가 2건 이상이면, 뒤 분배의 보고서에 적힌 과거 분배 이력·납입 내역이 앞 분배 보고서와 맞는지 대조한다.
    맞지 않으면 어느 쪽 숫자로 누적 워터폴을 돌려야 할지 정할 수 없으므로 계산하지 않는다(메모로 해소 불가, 자료 보완 후 재실행)."""
    dists = sorted(((d, s["quarter"]["period"]) for s in statements for d in s.get("distributions", [])), key=lambda p: p[0]["date"])
    if len(dists) < 2:
        return
    eq = lambda a, b: abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal("0.01")
    problems = []
    dates = [d["date"] for d, _ in dists]
    for dt in sorted({x for x in dates if dates.count(x) > 1}):
        problems.append(f"같은 날짜({dt}) 분배가 보고서 {dates.count(dt)}곳에 있음")
    for j, (later, lp) in enumerate(dists):
        for earlier, ep in dists[:j]:
            if earlier["date"] == later["date"]:
                continue
            hit = next((p for p in later.get("prior_distributions", []) if p["date"] == earlier["date"]), None)
            if hit is None:
                problems.append(f"{lp} 보고서의 {later['date']} 분배 이력에 {ep} 보고서의 {earlier['date']} 분배가 없음")
            elif not eq(hit["gross"], earlier["gross"]) or not eq(hit["gp_paid"], earlier["gp_carry_billed"]):
                problems.append(f"{lp} 보고서에 적힌 {earlier['date']} 분배(총액 {hit['gross']}, GP {hit['gp_paid']})가 "
                                f"{ep} 보고서(총액 {earlier['gross']}, GP 청구 {earlier['gp_carry_billed']})와 다름")
            miss = [c for c in earlier.get("contributions", [])
                    if not any(c2["date"] == c["date"] and eq(c2["amount"], c["amount"]) for c2 in later.get("contributions", []))]
            if miss:
                problems.append(f"{ep} 보고서의 납입 {', '.join(c['date'] + ' ' + c['amount'] for c in miss)}이 {lp} 보고서 납입 내역에 없음")
    if problems:
        issues.append(_issue("blocker", "distribution_history",
                             f"검토 기간 분배 {len(dists)}건의 이력이 보고서끼리 맞지 않음: " + "; ".join(problems) +
                             " → 어느 숫자로 누적 워터폴을 계산할지 정할 수 없어 계산 보류(운용사에 정정 자료 요청 후 재실행)",
                             resolvable=False))
    else:
        notes.append(f"검토 기간 분배 {len(dists)}건({', '.join(dates)}): 보고서 간 분배 이력·납입 내역 일치 확인 → 날짜순 누적 워터폴로 각각 검사")


def resolve(docs: list, ext: dict, statements: list, attribution_issues: list | None = None, investor: str | None = None) -> dict:
    """docs: Document 목록, ext: doc_id -> 추출 결과(검증 통과분), statements: 파싱된 보고서 목록.
    attribution_issues: collect 단계에서 찾은 부속문서 귀속 확인 보류(머리말 펀드 식별자 없음·여러 개).
    investor: 이 실행의 검증 대상 투자자(실행 상태에 고정된 값). 없으면 시작 기본값."""
    investor = investor or investor_key()
    issues, notes, tl = list(attribution_issues or []), [], {}
    lpa = [d for d in docs if d.kind == "lpa"]
    if len(lpa) != 1:
        issues.append(_issue("blocker", "lpa", f"LPA 문서가 {len(lpa)}개 — 정확히 1개여야 함", resolvable=False))
        return {"timeline": {}, "issues": issues, "notes": notes}
    L = lpa[0]
    lx = ext.get(L.doc_id, {})
    for f in FIELD_KO:
        e = lx.get(f)
        if e is None:
            issues.append(_issue("blocker", "missing_field", f"LPA에서 '{FIELD_KO[f]}'를 검증된 근거와 함께 찾지 못함 → 사람 입력 필요", L.doc_id))
            continue
        tl[f] = [{"value": e["value"], "from": None, "kind": "lpa", "doc": e["doc_id"], "section": e["section"],
                  "page": e["page"], "quote": e["quote"]}]

    # ---- 변경계약: 번호 연속성, 참조 문서 존재 여부
    amends = sorted([d for d in docs if d.kind == "amendment"], key=lambda d: d.number or 0)
    have = {d.number for d in amends}
    for d in amends:
        ax = ext.get(d.doc_id, {})
        _crosscheck_issue(issues, notes, d, ax)
        for ref in ax.get("references", []):
            if ref not in have:
                issues.append(_issue("blocker", "missing_document",
                                     f"{d.doc_id}가 참조하는 Amendment No. {ref}가 제공되지 않음 → 그 문서의 조건 변경을 알 수 없어 계산 보류", d.doc_id,
                                     resolvable=False))
        if not ax.get("effective"):
            issues.append(_issue("blocker", "amendment", f"{d.doc_id}의 시행일을 찾지 못함 → 언제부터 적용할지 알 수 없어 계산 보류", d.doc_id,
                                 resolvable=False))
        _addendum_unread(issues, d, ax)
        for c in ax.get("changes", []):
            tl.setdefault(c["field"], []).append({"value": c["value"], "from": c["from_date"], "kind": "amendment",
                                                 "doc": d.doc_id, "section": c["section"], "page": c["page"], "quote": c["quote"]})
            notes.append(f"{d.doc_id} §{c['section']}: {FIELD_KO[c['field']]} → {show_value(c['field'], c['value'])} ({c['from_date']}부터)")
    if amends and max(have) != len(have):
        issues.append(_issue("blocker", "missing_document", f"변경계약 번호가 연속되지 않음: {sorted(have)} → 빠진 변경계약의 조건 변경을 알 수 없어 계산 보류",
                             resolvable=False))

    # ---- 사이드레터: 수신인이 이 투자자·이 클래스인지, MFN
    #      v3.4: 대상이 다른 서신은 '적용하지 않음'(조건표에 넣지 않고 그 사실과 이유를 남김).
    #      수신인 표기만으로 귀속을 정할 수 없으면(클래스 미표기 등) 조용히 적용·무시하지 않고 판단 보류.
    #      (보고서 '자체'의 명의가 다르면 차단 — agent.statement_identity_problems, 다른 처리)
    excluded = []
    for d in [d for d in docs if d.kind == "side_letter"]:
        sx = ext.get(d.doc_id, {})
        _crosscheck_issue(issues, notes, d, sx)          # 수신인 판정(적용 안 함·귀속 보류)보다 먼저: 판독이 다르면 빠지지 않고 보류
        addressee = sx.get("addressee") or ""
        rel = match_party(addressee, investor) if addressee else "unclear"
        if rel == "different":
            a, t = party_of(addressee), party_of(investor)
            why = (f"투자자는 같고 클래스가 다름({(a['class_id'] or '').upper()}≠{(t['class_id'] or '').upper()})"
                   if a["investor_id"] == t["investor_id"] else "다른 투자자")
            excluded.append({"doc": d.doc_id, "kind": "side_letter", "addressee": addressee, "target": investor,
                             "reason": f"수신인 '{addressee}' — 검토 대상 '{investor}'와 {why}"})
            notes.append(f"{d.doc_id}: 수신인이 이 투자자가 아님('{addressee}': {why}) → 적용하지 않음")
            continue
        if rel == "unclear":
            fields = sorted({c["field"] for c in sx.get("changes", [])}) or None
            issues.append(_issue("blocker", "investor_attribution",
                                 f"{d.doc_id}: 수신인 '{addressee or '(읽지 못함)'}'만으로는 검토 대상 '{investor}'의 서신인지 정할 수 없음"
                                 "(클래스 표기가 한쪽에만 있거나 뜻을 모르는 표기가 다름) → 적용하지도 무시하지도 않고 계산 보류"
                                 "(수신인을 특정한 자료를 받아 다시 실행하거나, 적용할 값을 근거와 함께 직접 입력)",
                                 d.doc_id, fields=fields, resolvable=False, addressee=addressee))
            continue
        _addendum_unread(issues, d, sx)
        for c in sx.get("changes", []):
            f = c["field"]
            if any(e["kind"] == "amendment" for e in tl.get(f, [])):
                issues.append(_issue("blocker", "precedence", f"'{FIELD_KO[f]}'를 사이드레터와 변경계약이 모두 정함 → 어느 쪽이 우선인지 문서로 확정 불가"
                                     "(적용할 값을 근거와 함께 직접 입력)", d.doc_id, c["section"], fields=[f], resolvable=False))
            base = next((e for e in tl.get(f, []) if e["kind"] == "lpa"), None)
            tl.setdefault(f, []).append({"value": c["value"], "from": None, "kind": "side_letter", "doc": d.doc_id,
                                         "section": c["section"], "page": c["page"], "quote": c["quote"]})
            if base:
                notes.append(f"적용 조건 결정: LPA §{base['section']}의 {FIELD_KO[f]} {show_value(f, base['value'])}는 인용이 원문과 일치하지만, "
                             f"이 투자자에게는 사이드레터 §{c['section']}의 {show_value(f, c['value'])}가 우선 적용")
        if sx.get("mfn"):
            issues.append(_issue("blocker", "mfn", "사이드레터에 MFN(다른 투자자의 더 유리한 조건을 선택할 권리) 조항이 있으나, "
                                 "선택권 행사 여부와 다른 투자자 조건이 문서에 없음 → 최종 요율 확정 불가", d.doc_id))

    # ---- 키맨 통지
    for d in [d for d in docs if d.kind == "notice"]:
        _crosscheck_issue(issues, notes, d, ext.get(d.doc_id, {}))
        for c in ext.get(d.doc_id, {}).get("changes", []):
            orig = tl.get("investment_period_end", [{}])[0].get("value")
            if orig and c["value"] and c["value"] >= orig:
                issues.append(_issue("warning", "key_person", f"통지된 종료일 {c['value']}이 원래 종료일 {orig}보다 늦음", d.doc_id))
            tl.setdefault("investment_period_end", []).append({"value": c["value"], "from": None, "kind": "notice", "doc": d.doc_id,
                                                               "section": c["section"], "page": c["page"], "quote": c["quote"]})
            notes.append(f"{d.doc_id}: 키맨 사건으로 투자기간 종료일 {orig} → {c['value']}")

    # ---- 복수 분배: 날짜순으로 모두 검사하되, 뒤 분배 보고서의 '과거 분배 이력'이 앞 분배와 맞아야 한다(2026-12 외부 검증 F)
    _distribution_history(issues, notes, statements)
    # ---- 최종 분배 표시: 분배가 있는 경우에만 Yes/No가 명시되어야 한다(분배가 없는 보고서에는 요구하지 않음).
    #      표시 없음·판독 불가·상충은 클로백(최종 정산) 대상인지 알 수 없으므로 보류(2026-12 재평가 4.4, 평가자 보완 B)
    for x in statements:
        for d in x.get("distributions", []):
            st = d.get("final_state", "yes" if d.get("final") else "no")
            if st not in ("yes", "no"):
                why = {"missing": "표시가 없음", "unreadable": "Yes/No로 읽을 수 없음", "conflict": "서로 다른 표시가 있음",
                       "duplicate": "같은 표시가 두 번 나옴"}.get(st, st)
                issues.append(_issue("blocker", "final_flag",
                                     f"{x['quarter']['period']} 보고서 {d['date']} 분배의 최종 분배 여부(Final distribution)가 {why} "
                                     "→ 최종 정산(클로백) 대상인지 알 수 없어 계산 보류(운용사 확인 후 재실행)",
                                     x["quarter"].get("source"), d["date"], resolvable=False))

    # ---- 조항 개념 점검: 처리하지 않는 조항을 조용히 넘기지 않는다
    has_notice = any(d.kind == "notice" for d in docs)
    any_final = any(d.get("final") for s in statements for d in s.get("distributions", []))
    seen = set()
    for d in docs:
        for cl in d.clauses:
            low = cl.text.lower()
            for key, pat, ko in CONCEPTS:
                if not re.search(pat, low) or (d.doc_id, key) in seen:
                    continue
                seen.add((d.doc_id, key))          # 같은 문서에서 같은 개념은 첫 조항만 보고
                if key == "key_person" and d.kind == "lpa":
                    notes.append(f"{ko}({_sec(cl.section)}): " + ("통지 문서 반영" if has_notice else "사건 통지 없음 → 원래 투자기간 적용"))
                elif key == "clawback":
                    if any_final:
                        # v3.2: 메모로 해소할 수 없다. 클로백 정산은 이 프로그램이 계산하지 않으므로, 검토 메모를 적어도
                        # '차이 없음'으로 완료하지 않는다(v3.1은 'checked by reviewer' 메모로 무차이 완료됐다 — 재평가 결함 3)
                        issues.append(_issue("blocker", key, f"{ko}: 최종 분배가 포함됨 → 클로백 정산은 미지원(이 도구로는 완료할 수 없음, 별도 수기 검토)",
                                             d.doc_id, cl.section, resolvable=False))
                    else:
                        notes.append(f"{ko}({_sec(cl.section)}): 최종 분배 때만 적용 — 이번 검토 기간은 중간 분배라 해당 없음(미지원 기능)")
                elif key == "org_expenses":
                    notes.append(f"{ko}({_sec(cl.section)}): 계산에 반영")
                elif key == "successor":
                    notes.append(f"{ko}({_sec(cl.section)}): 다른 펀드 대상 → 이 펀드 계산에서 제외")
                elif key in ("fee_waiver", "excused"):
                    issues.append(_issue("blocker", key, f"{ko} 발견({_sec(cl.section)}): 이 도구는 처리하지 않음 → 계산 결과를 낼 수 없음(수기 검토)",
                                         d.doc_id, cl.section, resolvable=False))
    # ---- v3.4 항목 3: 반올림·잔액 배정 조항 → 분배 유무와 관계없이 보류(메모로 해소 불가). 조항 내용이 이 도구의 정책
    #      (운용사 몫을 먼저 센트로 반올림하고 나머지를 투자자에게)과 같아 보여도 판독하지 않으므로 계산하지 않는다.
    for d in docs:
        cl = next((c for c in d.clauses if is_rounding_clause(c.text)), None)
        if cl is not None:
            issues.append(_issue("blocker", "rounding",
                                 f"반올림·잔액 배정 조항 발견({_sec(cl.section)}): \"{cl.text[:90]}\" → 이 도구의 배정 정책(운용사 몫을 먼저 센트로 "
                                 "반올림하고 나머지를 투자자에게)과 다를 수 있어 계산하지 않음(수기 검토)", d.doc_id, cl.section, resolvable=False))
    # ---- v3.2.1: 최종 분배(Yes)인데 계약 문서에서 클로백 조항을 찾지 못한 경우. 반환 의무나 금액을 임의로 부과하지 않고(계산·상태 변화 없음),
    #      최종 정산을 이 도구가 검토하지 않았다는 사실만 따로 표시한다(v3.1 공식 보고서 B절: '미지원 정산의 검토 여부를 별도 표시').
    #      조항이 있으면 위에서 이미 보류(blocker)된다.
    finals = [(x["quarter"]["period"], d["date"]) for x in statements for d in x.get("distributions", []) if d.get("final")]
    final_unreviewed = []
    if finals and not any(k == "clawback" for _, k in seen):
        final_unreviewed = [{"period": p, "date": dt} for p, dt in finals]
        notes.append("최종 분배 정산: " + ", ".join(dt for _, dt in finals) + " 분배가 최종 분배(Final distribution: Yes)로 표시됨. "
                     "계약 문서에서 클로백(성과보수 반환) 조항을 찾지 못함 → 반환 의무·금액을 부과하지 않음. "
                     "최종 정산은 이 도구가 검토하지 않음(미검토, 별도 수기 확인)")
    notes = list(dict.fromkeys(notes))

    # ---- 값의 상식 점검(v3.4 항목 3: 판정식을 value_constraints로 분리 — 승인 단계에서 수정 후 값에도 같은 식을 쓴다. 이 단계의 동작은 그대로)
    def val(f):
        try:
            return Decimal(tl[f][-1]["value"])
        except Exception:
            return None
    for f in RANGE_FIELDS:
        for e in tl.get(f, []):
            for p in value_constraints({f: e["value"]}):
                issues.append(_issue("blocker", "plausibility", p["message"], e["doc"], e["section"], fields=[f], resolvable=False))
    if val("mgmt_rate_post") is not None and val("mgmt_rate_ip") is not None and val("mgmt_rate_post") > val("mgmt_rate_ip"):
        issues.append(_issue("warning", "plausibility", "투자기간 후 요율이 투자기간 요율보다 높음 — 확인 필요"))
    for p in value_constraints({"catchup": val("catchup"), "carry": val("carry")}):
        issues.append(_issue("blocker", "plausibility", p["message"], None, "catchup", fields=["catchup", "carry"], resolvable=False))
    if val("hurdle") is not None and val("hurdle") >= Decimal("0.2"):
        issues.append(_issue("warning", "plausibility", f"기준수익률 {val('hurdle')}가 이례적으로 높음 — 확인 필요"))
    dc = tl.get("day_count", [{}])[0].get("value")
    for p in value_constraints({"day_count": dc}):
        issues.append(_issue("blocker", "plausibility", p["message"], None, "day_count", fields=["day_count"], resolvable=False))
    out = {"timeline": tl, "issues": issues, "notes": notes}
    if excluded:                                           # 대상이 다른 서신이 있을 때만 덧붙인다(그 밖의 실행 기록 형식은 그대로)
        out["excluded_documents"] = excluded
    if final_unreviewed:                                   # 해당 사례에서만 덧붙인다(그 밖의 실행 기록 형식은 그대로)
        out["final_settlement_unreviewed"] = final_unreviewed
    return out
