"""FeeGuard 에이전트 (LangGraph 상태 그래프).

  plan → collect → extract ⇄ verify(최대 3회) → resolve → approve(사람 승인: 중단·재개) → compute → report

종료 조건
  done          : 질의서까지 작성 완료
  needs_human   : 판단 보류 사항(blocker)이 남아 사람 입력이 필요 (자동 평가 모드에서 blocker가 있으면 여기서 멈춤)
  rejected      : 승인자가 조건표를 반려
  stopped_input : 문서·보고서가 없거나 보고서 필수 항목을 읽지 못함

1차 대비: 자동 승인 대신 LangGraph interrupt()로 실제로 멈추고, 승인자·수정값·사유를 받아 재개한다(외부 평가 7번).
"""
from __future__ import annotations

import operator
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import StateGraph, END
from langgraph.types import interrupt

from . import calc, report
from .docs import read_document, HybridIndex
from .extract import OfflineExtractor, HallucinationInjector, verify_field, as_dict, FIELD_SPECS
from . import RULES_VERSION
from .resolve import investor_key
from .memory import ApprovalMemory, docset_hash, terms_hash
from .money import D
from .resolve import resolve
from .statements import parse_statement
from .terms import Terms, FIELD_KO, FIELD_TYPES, typed
from .money import to_date

MAX_ATTEMPTS = 3
RUNTIME: dict = {}        # run_id -> 직렬화하지 않는 객체(추출기, 문서, 색인). 재개 시 없으면 다시 만든다


class S(TypedDict, total=False):
    fund_id: str
    fund_dir: str
    run_id: str
    mode: str                 # interactive | scripted
    memory_dir: str
    extractor: str
    events: Annotated[list, operator.add]
    docs: list
    statements: list
    attribution_issues: list  # 부속문서 귀속 확인 보류(v3.1)
    input_manifest: dict      # 이 실행이 읽은 입력 파일 목록과 지문(v3.1: 승인 대기 중 추가·삭제·교체 감지)
    revision: int             # 같은 업무의 실행 차수(입력 변경으로 다시 시작하면 1씩 증가)
    supersedes: str           # 이 실행이 대체한 이전 실행 ID
    investor: str             # 이 실행의 검증 대상 투자자(발행물·최신본을 투자자별로 분리)
    published: dict           # 발행 결과(실행 폴더·latest.json·파일 목록) — runner가 기록
    ext: dict
    failures: dict
    attempts: int
    resolution: dict
    approval: dict
    approval_errors: list
    terms_source: str
    results: dict
    report: dict
    hold_request: dict        # 보류 시 운용사 자료 요청서
    scope: dict               # v3.4: 실행 시작 시 고정한 검토 의뢰 범위(펀드·투자자·클래스·기간·예상 분기·필수 문서·변경계약 확인 상태)
    intake: dict              # v3.4: 받아야 하는 분기 대비 받은 분기(없는 분기·범위 밖 분기)
    applied_decision: dict    # v3.4 항목 4: 이 실행에 실제로 적용된 사람 결정(종류·승인자·수정값·해소 내용·시각) — 중단 뒤 재개 결정과 비교
    decision_notice: str      # v3.4 항목 4: 재개 때 낸 결정이 적용되지 않았다는 안내
    status: str
    stop_reason: str


def ev(stage, tool, msg, level="·"):
    return {"t": datetime.now().strftime("%H:%M:%S"), "stage": stage, "tool": tool, "msg": msg, "level": level}


def _rt(s: S) -> dict:
    rt = RUNTIME.setdefault(s["run_id"], {})
    if "docs" not in rt:
        rt["docs"] = {d["doc_id"]: read_document(d["path"]) for d in s.get("docs", [])}
        rt["index"] = {k: HybridIndex(v.clauses) for k, v in rt["docs"].items() if v.kind == "lpa"}
    if "extractor" not in rt:
        rt["extractor"] = OfflineExtractor()
    return rt


# ============================================================ nodes
def input_files(fund_dir, sub):
    """입력 파일 선택 규칙(실행 시작과 승인 재개 직전에 똑같이 쓴다): .pdf/.txt, 같은 이름이면 PDF."""
    files = {}
    for p in sorted((Path(fund_dir) / sub).glob("*")):
        if p.suffix.lower() in (".pdf", ".txt"):
            if p.stem not in files or p.suffix.lower() == ".pdf":     # PDF가 있으면 PDF를 읽는다
                files[p.stem] = p
    return list(files.values())


def input_manifest(fund_dir) -> dict:
    import hashlib
    return {f"{sub}/{p.name}": hashlib.sha256(p.read_bytes()).hexdigest()
            for sub in ("documents", "statements") for p in input_files(fund_dir, sub)}


# ============================================================ v3.4 검토 의뢰 범위
UNSPECIFIED_SCOPE_HINT = "연간 검토라면 --review-from/--review-to 지정 필요"
AMENDMENT_TODO = ("입력된 문서 외에 {period} 중 체결·시행된 변경계약·사이드레터가 없는지 운용사에 확인"
                  "(이 도구는 받지 않은 문서의 존재를 알 수 없음)")


def _quarter_of(d):
    return (d.month - 1) // 3 + 1


def review_period_problems(review_period) -> list[str]:
    """의뢰 기간 입력 검사: 둘 다 주거나 둘 다 생략, YYYY-MM-DD, 분기 시작일~분기 말일, 시작 ≤ 끝."""
    if not review_period:
        return []
    frm, to = (list(review_period) + [None, None])[:2]
    if not frm and not to:
        return []
    if not frm or not to:
        return ["시작일과 종료일을 둘 다 지정해야 함(하나만 지정됨)"]
    out = []
    for name, t in (("시작일", frm), ("종료일", to)):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(t)) or not _valid_date(t):
            out.append(f"{name} '{t}' 날짜 형식 오류(YYYY-MM-DD)")
    if out:
        return out
    from datetime import timedelta
    a, b = to_date(frm), to_date(to)
    if a.day != 1 or a.month not in (1, 4, 7, 10):
        out.append(f"시작일 {frm}이 분기 시작일(1/1·4/1·7/1·10/1)이 아님")
    if (b + timedelta(days=1)).day != 1 or b.month not in (3, 6, 9, 12):
        out.append(f"종료일 {to}이 분기 말일(3/31·6/30·9/30·12/31)이 아님")
    if a > b:
        out.append(f"시작일 {frm}이 종료일 {to}보다 늦음")
    return out


def expected_quarters(frm: str, to: str) -> list[dict]:
    from datetime import date, timedelta
    a, b, out = to_date(frm), to_date(to), []
    y, q = a.year, _quarter_of(a)
    while True:
        st = date(y, 3 * q - 2, 1)
        if st > b:
            return out
        nxt = date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1)
        out.append({"period": f"{y}Q{q}", "start": str(st), "end": str(nxt - timedelta(days=1))})
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)


def make_scope(fund_id, investor, review_period=None, amendments_check=None) -> dict:
    """실행 시작 시 의뢰 범위를 한 번 고정한다(이후 바뀌지 않고, 새 차수·재검사에 그대로 승계)."""
    from .resolve import party_of
    p = party_of(investor)
    frm, to = (list(review_period or []) + [None, None])[:2]
    specified = bool(frm or to)
    sc = {"source": "의뢰 입력" if specified else "미지정", "fund_id": fund_id, "investor": investor,
          "investor_id": p["investor_id"], "class_id": p["class_id"],
          "period_start": frm if specified else None, "period_end": to if specified else None,
          "expected_quarters": None, "required_documents": None,
          "fixed_at": datetime.now().isoformat(timespec="seconds")}
    if specified and not review_period_problems((frm, to)):
        eq = expected_quarters(frm, to)
        sc["expected_quarters"] = [q["period"] for q in eq]
        sc["required_documents"] = ["LPA(유한책임조합계약서)"] + [f"{q['period']} 분기 보고서({q['start']}~{q['end']})" for q in eq]
    period = f"{frm}~{to}" if specified else "검토 기간"
    if amendments_check:
        sc["amendment_check"] = {"status": "담당자 확인(입력값)", "note": str(amendments_check)}
    else:
        sc["amendment_check"] = {"status": "미확인", "note": "담당자 확인 사항: " + AMENDMENT_TODO.format(period=period)}
    return sc


def plan(s: S):
    fd = Path(s["fund_dir"])
    sc = s.get("scope") or {}
    if sc.get("period_start") or sc.get("period_end"):
        bad = review_period_problems((sc.get("period_start"), sc.get("period_end")))
        if bad:
            why = "의뢰 범위 입력 오류: " + "; ".join(bad) + " → 계산하지 않음(--review-from/--review-to를 고쳐 다시 실행)"
            return {"status": "stopped_input", "stop_reason": why, "events": [ev("plan", "Orchestrator", why, "✗")]}
    docs, stmts = input_files(fd, "documents"), input_files(fd, "statements")
    if not docs or not stmts:
        return {"status": "stopped_input", "stop_reason": "계약 문서 또는 분기 보고서가 없음",
                "events": [ev("plan", "Orchestrator", "입력 부족: 계약 문서·분기 보고서가 모두 있어야 함 → 종료", "✗")]}
    RUNTIME.setdefault(s["run_id"], {})["doc_paths"] = docs
    evs = [ev("plan", "Orchestrator",
              f"{s['fund_id']}: 계약 문서 {len(docs)}개({', '.join(p.stem for p in docs)}), 분기 보고서 {len(stmts)}개 확인 → "
              f"계획: 문서 읽기 → 조건 추출·3단 검증 → 사람 승인 → 분기별 재계산·대조·원인 진단 → 기간 영향 집계 → 질의서")]
    if sc.get("period_start"):
        evs.append(ev("plan", "Orchestrator", f"의뢰 범위(실행 시작 시 고정): {sc['period_start']}~{sc['period_end']} · 투자자 {sc['investor']}"
                      + (f"(클래스 {sc['class_id'].upper()})" if sc.get("class_id") else "")
                      + f" · 예상 분기 {', '.join(sc['expected_quarters'])} · 필수 자료 {len(sc['required_documents'])}건 · "
                      f"변경계약 확인 상태: {sc['amendment_check']['status']}"))
    elif sc:
        evs.append(ev("plan", "Orchestrator", f"의뢰 범위 미지정 — 받은 보고서의 분기만 검사함. {UNSPECIFIED_SCOPE_HINT}", "!"))
    return {"docs": [{"doc_id": p.stem, "path": str(p)} for p in docs],
            "statements": [{"path": str(p)} for p in stmts], "attempts": 0, "failures": {}, "status": "running", "events": evs}


def check_intake(s: S, stmts: list) -> tuple[dict, str | None, str | None]:
    """받아야 하는 분기(의뢰 범위) 대비 받은 분기. 반환: (intake, 중단 사유 또는 None, 자료 대기 사유 또는 None).
    · 범위 밖 보고서 → 중단(조용히 빼지 않음: 받은 자료 ≠ 검사한 자료가 되지 않게)
    · 범위 안에서 받은 분기 사이 공백은 statement_identity_problems가 이미 '비어 있음(분기 누락)'으로 멈춤
    · 범위의 앞·뒤 분기 미수령 → 자료 대기(계산·승인 요청 없음)"""
    sc = s.get("scope") or {}
    got = [x["quarter"]["period"] for x in stmts]
    if not sc.get("expected_quarters"):
        return {"specified": False, "expected": None, "received": got, "missing": [], "outside": []}, None, None
    eq = expected_quarters(sc["period_start"], sc["period_end"])
    want = [q["period"] for q in eq]
    outside = [p for p in got if p not in want]
    missing = [{**q, "reason": "보고서 없음"} for q in eq if q["period"] not in got]
    intake = {"specified": True, "expected": want, "received": got, "missing": missing, "outside": outside}
    if outside:
        return intake, (f"의뢰 범위 밖 보고서 {', '.join(outside)}(의뢰 {sc['period_start']}~{sc['period_end']}) "
                        "→ 범위를 고치거나 그 파일을 statements에서 빼고 다시 실행"), None
    if missing:
        return intake, None, ("자료 대기: " + ", ".join(f"{q['period']} 분기 보고서({q['start']}~{q['end']})" for q in missing)
                              + f" — 의뢰 범위 {sc['period_start']}~{sc['period_end']} 중 받지 않은 분기 → 계산·승인 요청 없이 대기. "
                              f"자료를 statements에 넣은 뒤 python -m feeguard recheck {s['fund_id']}")
    return intake, None, None


def data_request_md(s: S) -> str:
    """자료 대기 시 운용사 자료 요청서(초안, 발송하지 않음)."""
    sc, it = s.get("scope") or {}, s.get("intake") or {}
    L = [f"# {s['fund_id']} 운용사 자료 요청 (검토 의뢰 범위의 분기 보고서 미수령)", "",
         "[초안 — 이 도구는 발송하지 않음]", "",
         f"- 의뢰 범위: {sc.get('period_start')}~{sc.get('period_end')} · 투자자 {sc.get('investor')}",
         f"- 예상 분기: {', '.join(it.get('expected') or [])} / 받은 분기: {', '.join(it.get('received') or []) or '없음'}", "",
         "## 요청 항목", ""]
    L += [f"{n}. {q['period']} 분기 보고서(자본계정 명세, {q['start']}~{q['end']})" for n, q in enumerate(it.get("missing") or [], 1)]
    L += ["", "## 담당자 확인 사항", "", f"- {sc.get('amendment_check', {}).get('note', '')}", "",
          "## 다음 조치", "", f"자료를 statements 폴더에 넣은 뒤: python -m feeguard recheck {s['fund_id']}"]
    return "\n".join(L) + "\n"


def collect(s: S):
    rt = RUNTIME.setdefault(s["run_id"], {})
    rt.pop("docs", None)
    docs, evs = [], []
    for d in s["docs"]:
        doc = read_document(d["path"])
        docs.append({"doc_id": doc.doc_id, "path": d["path"], "kind": doc.kind, "sha256": doc.sha256,
                     "number": doc.number, "pages": doc.pages, "n_clauses": len(doc.clauses)})
    rt.update(_rt({**s, "docs": docs}))
    kinds = {"lpa": "LPA", "amendment": "변경계약", "side_letter": "사이드레터", "notice": "통지", "unknown": "미분류"}
    evs.append(ev("collect", "T1 문서읽기", " / ".join(f"{d['doc_id']}={kinds[d['kind']]}({d['n_clauses']}개 조항, {d['pages']}쪽)" for d in docs)))
    unknown_docs = [d["doc_id"] for d in docs if d["kind"] == "unknown"]
    if unknown_docs:
        # v3.2: 종류를 모르는 문서를 빼고 계산을 끝내지 않는다. 그 문서가 요율을 바꾸는 변경계약·사이드레터일 수 있다
        # (v3.1은 경고만 남기고 정상 완료했다 — 2026-12-12 재검증 결함 1). 관계없는 문서면 documents 폴더에서 빼고 다시 실행한다.
        why = ("계약 문서 종류를 판별하지 못함: " + ", ".join(unknown_docs) +
               " → 조건에 영향을 주는 문서일 수 있어 계산하지 않음(제목 확인, 또는 관계없는 문서면 documents 폴더에서 제외 후 재실행)")
        return {"docs": docs, "status": "stopped_input", "stop_reason": "입력 문서 확인 필요: " + why,
                "events": evs + [ev("collect", "T1 문서읽기", why, "✗")]}
    idx_mode = next(iter(rt["index"].values())).mode if rt["index"] else "-"
    evs.append(ev("collect", "T2 조항검색", f"LPA 조항 색인 생성: 하이브리드 검색 [{idx_mode}]"))
    stmts, bad = [], []
    for st in s["statements"]:
        try:
            p = parse_statement(st["path"])
        except Exception as e:
            bad.append(f"{Path(st['path']).name}: {e}")
            continue
        if p["issues"]:
            bad += [f"{p['quarter']['period']}({Path(st['path']).name}): {i}" for i in p["issues"]]
        stmts.append({"path": st["path"], "quarter": p["quarter"], "distributions": p["distributions"],
                      "identity": p["identity"], "sha256": p["sha256"],
                      "unparsed_text": p["unparsed_text"], "line_check": p["line_check"]})
    stmts.sort(key=lambda x: x["quarter"]["start"])
    if bad:
        return {"docs": docs, "status": "stopped_input", "stop_reason": "; ".join(bad),
                "events": evs + [ev("collect", "T1 보고서읽기", "보고서 필수 항목을 읽지 못함 → 종료: " + "; ".join(bad), "✗")]}
    from .resolve import attribution
    fund_ref = _fund_reference(rt["docs"])
    wrong = statement_identity_problems(stmts, fund_ref, _inv(s))
    a_stop, a_hold = attribution(list(rt["docs"].values()), fund_ref or _statement_fund_ref(stmts))
    wrong += a_stop
    # v3.4: 받은 자료와 받아야 하는 자료(의뢰 범위)를 따로 본다
    intake, out_stop, wait = check_intake(s, stmts)
    if out_stop:
        wrong.append(out_stop)
    if wrong:
        return {"docs": docs, "statements": stmts, "intake": intake, "status": "stopped_input", "stop_reason": "입력 문서 확인 필요: " + "; ".join(wrong),
                "events": evs + [ev("collect", "T1 보고서읽기", "보고서 귀속·중복·기간 확인 실패 → 계산하지 않고 종료: " + "; ".join(wrong), "✗")]}
    if wait:
        return {"docs": docs, "statements": stmts, "intake": intake, "status": "awaiting_documents", "stop_reason": wait,
                "events": evs + [ev("collect", "T1 보고서읽기", f"의뢰 범위 {', '.join(intake['expected'])} 중 받은 분기 {', '.join(intake['received'])} → " + wait, "⏸")]}
    if intake["specified"]:
        evs.append(ev("collect", "T1 보고서읽기", f"의뢰 범위 대조: 예상 분기 {', '.join(intake['expected'])} = 받은 분기(누락·범위 밖 없음)", "✓"))
    evs.append(ev("collect", "T1 보고서읽기", f"분기 보고서 PDF {len(stmts)}개에서 숫자 읽기 완료: " +
                  ", ".join(x["quarter"]["period"] + (f" (분배 {len(x['distributions'])}건)" if x["distributions"] else "") for x in stmts)))
    evs.append(ev("collect", "T1 보고서읽기", f"보고서 귀속 확인: 펀드·투자자·통화(USD) 일치, 중복 없음, 기간 연속 ({stmts[0]['quarter']['start']}~{stmts[-1]['quarter']['end']})", "✓"))
    nlines = sum(x["line_check"]["lines_classified"] for x in stmts)
    evs.append(ev("collect", "T1 보고서읽기", f"줄 단위 판독: {nlines}줄 모두 분류(숫자가 있는 미판독 줄 0)" +
                  (f", 숫자 없는 미판독 문장 {sum(len(x['unparsed_text']) for x in stmts)}건은 내부 메모에 표시" if any(x["unparsed_text"] for x in stmts) else ""), "✓"))
    if a_hold:
        evs.append(ev("collect", "T1 문서읽기", "부속문서 귀속 확인 필요: " + "; ".join(i["message"] for i in a_hold), "!"))
    man = {f"documents/{Path(d['path']).name}": d["sha256"] for d in docs}
    man.update({f"statements/{Path(x['path']).name}": x["sha256"] for x in stmts})
    return {"docs": docs, "statements": stmts, "attribution_issues": a_hold, "input_manifest": man, "intake": intake, "events": evs}


def _statement_fund_ref(stmts: list) -> str | None:
    """LPA에 펀드 식별자가 없을 때만 쓰는 보조 기준: 모든 보고서의 펀드 표기가 하나로 같으면 그 값."""
    refs = {x["identity"]["fund_ref"] for x in stmts}
    return next(iter(refs)) if len(refs) == 1 and None not in refs else None


SUPPORTED_CURRENCIES = {"USD"}


def _fund_reference(docs: dict) -> str | None:
    """LPA 머리말의 펀드 식별자(Fund ID / Fund reference / Deed no.). 없으면 None."""
    import re
    for d in docs.values():
        if d.kind == "lpa":
            m = re.search(r"(?:Fund ID:|Fund reference|Deed no\.)\s*([A-Za-z0-9][A-Za-z0-9_\-]*)", d.text)
            if m:
                return m.group(1)
    return None


def _inv(s) -> str:
    """이 실행의 검증 대상 투자자: 시작할 때 상태에 고정한 값. 승인·재개가 다른 프로세스에서 일어나도 바뀌지 않는다(v3.2)."""
    return s.get("investor") or investor_key()


def statement_identity_problems(stmts: list, fund_ref: str | None, investor: str | None = None) -> list[str]:
    """분기 보고서가 이 펀드·이 투자자·지원 통화의 것인지, 중복·겹침·공백이 없는지 확인한다(2026-12 외부 검증 D).
    하나라도 걸리면 계산하지 않는다 — 다른 펀드나 다른 통화의 숫자를 섞어 '이상 없음'을 내지 않기 위해."""
    from datetime import timedelta
    from .resolve import match_party
    out = []
    refs = {x["identity"]["fund_ref"] for x in stmts}
    if fund_ref and refs != {fund_ref}:
        out += [f"{x['quarter']['source']}: 펀드 표기 {x['identity']['fund_ref']} ≠ 계약서 {fund_ref}" for x in stmts if x["identity"]["fund_ref"] != fund_ref]
    elif not fund_ref and len(refs) > 1:
        out.append(f"보고서마다 펀드 표기가 다름: {sorted(refs)}")
    key = investor or investor_key()
    # v3.4: 보고서 '자체'의 명의가 검토 대상과 다르거나(투자자·클래스) 원문만으로 같다고 정할 수 없으면 차단한다.
    #       (대상이 다른 사이드레터를 '적용하지 않는' 것과는 다른 처리 — resolve.resolve)
    for x in stmts:
        rel = match_party(x["identity"]["investor"] or "", key)
        if rel == "different":
            out.append(f"{x['quarter']['source']}: 투자자 '{x['identity']['investor']}'가 검증 대상 투자자('{key}')와 정확히 같지 않음"
                       "(투자자 또는 클래스가 다름) → 다른 명의의 보고서")
        elif rel == "unclear":
            out.append(f"{x['quarter']['source']}: 투자자 '{x['identity']['investor']}'가 검증 대상 투자자('{key}')와 정확히 같지 않음"
                       "(클래스 표기가 한쪽에만 있거나 뜻을 모르는 표기가 다름) → 명의 확인 필요")
    out += [f"{x['quarter']['source']}: 통화 {x['identity']['currency']}는 지원하지 않음(지원: {', '.join(sorted(SUPPORTED_CURRENCIES))})"
            for x in stmts if x["identity"]["currency"] not in SUPPORTED_CURRENCIES]
    seen_hash, seen_period = {}, {}
    for x in stmts:
        src = x["quarter"]["source"]
        if x["sha256"] in seen_hash:
            out.append(f"{src}: {seen_hash[x['sha256']]}와 내용이 같은 파일(중복)")
        seen_hash.setdefault(x["sha256"], src)
        if x["quarter"]["period"] in seen_period:
            out.append(f"{src}: {x['quarter']['period']} 보고서가 2개({seen_period[x['quarter']['period']]}) — 정정본이면 하나만 남기고 다시 실행")
        seen_period.setdefault(x["quarter"]["period"], src)
    uniq = [x for x in stmts if seen_period.get(x["quarter"]["period"]) == x["quarter"]["source"]]
    for a, b in zip(uniq, uniq[1:]):
        end, start = to_date(a["quarter"]["end"]), to_date(b["quarter"]["start"])
        if start != end + timedelta(days=1):
            out.append(f"{a['quarter']['period']}({a['quarter']['end']}까지)와 {b['quarter']['period']}({b['quarter']['start']}부터) 사이 기간이 "
                       + ("비어 있음(분기 누락)" if start > end + timedelta(days=1) else "겹침"))
    return out


def extract(s: S):
    rt = _rt(s)
    ex = rt["extractor"]
    attempt = s["attempts"] + 1
    out = {k: dict(v) for k, v in (s.get("ext") or {}).items()}
    evs = []
    for d in s["docs"]:
        doc = rt["docs"][d["doc_id"]]
        if d["kind"] == "lpa":
            todo = list(FIELD_SPECS) if attempt == 1 else [k.split(":", 1)[1] for k in s["failures"] if k.startswith(d["doc_id"] + ":")]
            if not todo:
                continue
            got = ex.extract_lpa(doc, rt["index"][d["doc_id"]], todo)
            out.setdefault(d["doc_id"], {}).update({k: as_dict(v) for k, v in got.items()})
            evs.append(ev("extract", "T3 조건추출", f"[시도 {attempt}] {d['doc_id']}: {sum(v is not None for v in got.values())}/{len(todo)}개 항목 추출 (추출기: {ex.name})"))
        elif attempt == 1 and d["kind"] in ("amendment", "side_letter", "notice"):
            fn = {"amendment": ex.extract_amendment, "side_letter": ex.extract_side_letter, "notice": ex.extract_notice}[d["kind"]]
            r = fn(doc)
            r = {**r, "changes": [as_dict(c) for c in r.get("changes", [])]}
            out[d["doc_id"]] = r
            evs.append(ev("extract", "T3 조건추출", f"{d['doc_id']}: 조건 변경 {len(r['changes'])}건" +
                          (", MFN 조항 발견" if r.get("mfn") else "") + (f", 참조 문서 Amendment No.{r['references']}" if r.get("references") else "")
                          + (_crosscheck_summary(r["crosscheck"]) if r.get("crosscheck") else "")))      # D: Claude 경로에서만
    return {"ext": out, "attempts": attempt, "events": evs}


def _crosscheck_summary(cc: dict) -> str:
    from .crosscheck import summary
    return summary(cc)


def verify(s: S):
    rt = _rt(s)
    ext = {k: dict(v) for k, v in s["ext"].items()}
    failures, evs, n_ok = {}, [], 0
    from .extract import Extraction
    for d in s["docs"]:
        doc = rt["docs"][d["doc_id"]]
        if d["kind"] == "lpa":
            for f, e in list(ext.get(d["doc_id"], {}).items()):
                ok, why = verify_field(Extraction(**e), doc) if e else (False, ["추출값 없음"])
                if ok:
                    n_ok += 1
                else:
                    failures[f"{d['doc_id']}:{f}"] = why
                    ext[d["doc_id"]][f] = None
                    if e:
                        evs.append(ev("verify", "T6 인용검증", f"[{FIELD_KO[f]}] 폐기: {'; '.join(why)}", "!"))
        elif d["kind"] in ("amendment", "side_letter", "notice"):
            keep, dropped = [], list(ext.get(d["doc_id"], {}).get("dropped", []))
            for c in ext.get(d["doc_id"], {}).get("changes", []):
                ok, why = verify_field(Extraction(**c), doc)
                if ok:
                    keep.append(c); n_ok += 1
                else:
                    # 버린 변경을 기록해 둔다 → resolve.py가 판단 보류로 만든다(조용히 LPA 값으로 계산하지 않음, 2026-12 외부 검증 E)
                    dropped.append({"section": c["section"], "quote": c["quote"], "reason": "; ".join(why), "field": c["field"]})
                    evs.append(ev("verify", "T6 인용검증", f"{d['doc_id']} [{FIELD_KO[c['field']]}] 폐기: {'; '.join(why)} → 판단 보류로 넘김", "!"))
            ext[d["doc_id"]]["changes"] = keep
            ext[d["doc_id"]]["dropped"] = dropped
    retry = failures and s["attempts"] < MAX_ATTEMPTS
    if not failures:
        evs.append(ev("verify", "T6 인용검증", f"1단계(인용 존재)·2단계(인용 속 값·대상 조항) 통과: {n_ok}개 항목", "✓"))
    elif retry:
        evs.append(ev("verify", "T6 인용검증", f"{len(failures)}개 항목 검증 실패 → 해당 항목만 다시 추출 (시도 {s['attempts']}/{MAX_ATTEMPTS})", "!"))
    else:
        evs.append(ev("verify", "T6 인용검증", f"{MAX_ATTEMPTS}회 시도 후에도 {len(failures)}개 항목 근거 확보 실패: "
                      + ", ".join(FIELD_KO[k.split(':', 1)[1]] for k in failures) + " → 사람 입력 필요로 표시", "✗"))
    return {"ext": ext, "failures": failures, "events": evs}


def after_verify(s: S):
    return "extract" if s["failures"] and s["attempts"] < MAX_ATTEMPTS else "resolve"


def resolve_node(s: S):
    rt = _rt(s)
    r = resolve(list(rt["docs"].values()), s["ext"], s["statements"], s.get("attribution_issues"), investor=_inv(s))
    evs = [ev("resolve", "T6 적용조건", n) for n in r["notes"]]
    for i in r["issues"]:
        evs.append(ev("resolve", "T6 적용조건", ("판단 보류: " if i["level"] == "blocker" else "경고: ") + i["message"],
                      "✗" if i["level"] == "blocker" else "!"))
    nb = sum(i["level"] == "blocker" for i in r["issues"])
    evs.append(ev("resolve", "T6 적용조건", f"조건표 타임라인 작성: {len(r['timeline'])}개 조건, 판단 보류 {nb}건", "✓" if nb == 0 else "!"))
    return {"resolution": r, "events": evs}


def _spans(ds) -> str:
    """날짜 목록을 이어진 구간으로 줄여 쓴다: 2026-01-01~2026-03-31, 2026-11-20"""
    out = []
    for d in sorted(ds):
        if out and (d - out[-1][1]).days == 1:
            out[-1][1] = d
        else:
            out.append([d, d])
    return ", ".join(str(a) if a == b else f"{a}~{b}" for a, b in out)


class _ApplyCheck:
    """v3.4 항목 3: 사람 수정을 반영한 조건표로 '검토 기간에 실제로 쓰이는 날'의 값을 다시 검사한다.
    쓰이는 날 = calc.field_use_days(관리보수 계산일·분기 말·이번 분배일과 과거 분배일). 검토 기간 = _review_window(s)."""

    def __init__(self, s: S, tl: dict, edits: list):
        from .money import days
        self.tl, self.edits, self.t = tl, edits, Terms(tl)
        a, b = _review_window(s)
        self.window = list(days(to_date(a), to_date(b))) if a and b else []
        stmts = s.get("statements", [])
        dists = {d["date"] for x in stmts for d in x.get("distributions", [])}
        dists |= {p["date"] for x in stmts for d in x.get("distributions", []) for p in d.get("prior_distributions", [])}
        self.dists = sorted(to_date(d) for d in dists)
        self.use = calc.field_use_days(self.t, [x["quarter"] for x in stmts], self.dists)

    def entry(self, f, d):
        try:
            return self.t.entry_at(f, d)
        except KeyError:
            return None

    def _froms(self, f):
        return ", ".join(sorted({str(e.get("from") or "없음(처음부터)") for e in self.edits if e["field"] == f}))

    def uncovered(self, fields) -> list:
        """걸린 필드 중 검토 기간에 쓰이는 필드 모두가 쓰이는 모든 날에 이번 사람 수정값으로 적용되는지. 문제 목록(없으면 해소).
        걸린 필드가 모두 쓰이지 않을 때만 검토 기간 전체 날을 기준으로 본다(먼 미래 효력 수정으로 보류가 풀리지 않게)."""
        rel = [f for f in fields if self.use.get(f)]
        targets = [(f, self.use[f]) for f in rel] if rel else [(f, self.window) for f in fields]
        why = []
        for f, ds in targets:
            bad = [d for d in ds if (self.entry(f, d) or {}).get("kind") != "human"]
            if not bad:
                continue
            used = f"쓰이는 날 {_spans(ds)}" if rel else f"검토 기간 전체 {_spans(ds)}(이 기간에 계산에 쓰이지 않는 항목)"
            froms = self._froms(f)
            why.append(f"{FIELD_KO[f]} 수정값(효력일 {froms})이 {used} 중 {_spans(bad)}에 적용되지 않음" if froms else
                       f"{FIELD_KO[f]}를 입력하지 않음({used}) — 걸린 항목 중 검토 기간에 쓰이는 항목은 모두 직접 입력해야 함")
        return why

    def mfn_applies(self, fields) -> tuple[list, list]:
        """MFN 행사 요율: 사람이 고친 요율 중 검토 기간에 쓰이는 요율은 **각각** 쓰이는 날 중 하루 이상 이번 수정값이 적용돼야 통과
        (하나라도 하루도 적용되지 않으면 그 요율을 지목해 거부). 검토 기간에 쓰이지 않는 요율은 다른 요율이 적용되면 막지 않는다.
        고친 요율이 모두 쓰이지 않으면 거부. 적용 구간을 돌려준다(review.md 표시용)."""
        out, why = [], []
        w = f"{self.window[0]}~{self.window[-1]}" if self.window else "-"
        used = [f for f in fields if self.use.get(f)]
        for f in used:
            ds = self.use[f]
            hit = [d for d in ds if (self.entry(f, d) or {}).get("kind") == "human"]
            if hit:
                out.append({"field": f, "from": str(hit[0]), "to": str(hit[-1]), "days": len(hit),
                            "used_from": str(ds[0]), "used_to": str(ds[-1]), "full": len(hit) == len(ds)})
            else:
                why.append(f"MFN 행사 요율 {FIELD_KO[f]}(효력일 {self._froms(f)})이 검토 기간({w})에 적용되는 날이 없음 — "
                           f"{FIELD_KO[f]}가 쓰이는 날: {_spans(ds)}(이 날들은 기존 요율로 계산됨)")
        if not used:
            why += [f"MFN 행사 요율 {FIELD_KO[f]}(효력일 {self._froms(f)})이 검토 기간({w})에 적용되는 날이 없음 — "
                    f"이 검토 기간에는 {FIELD_KO[f]}가 계산에 쓰이지 않음" for f in fields]
        return (out if not why else []), why

    def common(self) -> list:
        """분배 유무와 관계없이: ① 계산에 쓰이는 날에 값이 없는 필드 ② 검토 시작일·조건 변경일·분배일마다 값 제약(범위·캐치업>성과보수율·연 일수)."""
        from .resolve import RANGE_FIELDS, value_constraints
        errs = []
        for f, ds in self.use.items():
            if f not in self.tl:
                continue                                          # 조건표에 아예 없는 항목은 '값이 없는 항목' 오류로 따로 알림
            bad = [d for d in ds if self.entry(f, d) is None]
            if bad:
                errs.append(f"{FIELD_KO[f]}: 계산에 쓰이는 날 중 값이 없는 날 {_spans(bad)} → 그날에 적용되는 값을 입력해야 함")
        pts = set(self.window[:1]) | set(self.dists) | set(self.t.change_points())
        seen = set()
        for d in sorted(pts):
            vals = {f: e["value"] for f in (*RANGE_FIELDS, "day_count") if (e := self.entry(f, d)) is not None}
            for p in value_constraints(vals):
                if p["message"] not in seen:
                    seen.add(p["message"])
                    errs.append(f"수정 후 조건 제약 위반({d} 기준): {p['message']}")
        return errs


def _apply_decision(s: S, decision: dict) -> tuple[dict | None, list]:
    """사람 결정을 검증하고 승인 기록을 만든다. 문제 있으면 (None, 오류목록)."""
    errs = []
    approver = (decision.get("approver") or "").strip()
    if not approver:
        errs.append("승인자 이름이 필요함")
    tl = {k: [dict(e) for e in v] for k, v in s["resolution"]["timeline"].items()}
    edits = []
    for ed in decision.get("edits", []):
        f = ed.get("field")
        if f not in FIELD_TYPES:
            errs.append(f"알 수 없는 조건: {f}"); continue
        try:
            v = typed(f, ed["value"])
        except Exception:
            errs.append(f"{FIELD_KO[f]} 값 형식 오류: {ed.get('value')}"); continue
        if FIELD_TYPES[f] == "rate" and not (D(0) <= v <= D(1)):
            errs.append(f"{FIELD_KO[f]} 값 범위 오류: {v}"); continue
        if f in ALLOWED and v not in ALLOWED[f]:
            errs.append(f"{FIELD_KO[f]} 허용되지 않는 값: {ed.get('value')} (가능: {', '.join(map(str, ALLOWED[f]))})"); continue
        if not ed.get("reason"):
            errs.append(f"{FIELD_KO[f]} 수정 사유(근거)가 필요함"); continue
        old, src = None, None
        try:
            if f in tl:
                src = Terms(tl).entry_at(f, to_date(ed.get("from")))
                old = src["value"]
        except KeyError:
            pass
        # 문서 근거가 있는 값을 다른 값으로 바꾸면, 승인자가 원문을 보고 의도적으로 바꾼다는 확인이 있어야 한다.
        # (입력 화면이 아니라 여기서 막아야 명령줄 approve 등 어떤 경로로도 우회되지 않는다)
        overrides = None
        if src and src["kind"] != "human" and typed(f, src["value"]) != v:
            overrides = {"doc": src.get("doc"), "section": src.get("section"), "quote": src.get("quote", "")[:160], "value": src["value"]}
            if not ed.get("confirmed"):
                errs.append(f"{FIELD_KO[f]}: 원문 근거({src.get('doc')} {src.get('section')} \"{src.get('quote', '')[:60]}…\")의 값 {src['value']}와 다른 "
                            f"{ed['value']}로 수정하려 함 → 의도한 변경이면 확인 필요")
                continue
        tl.setdefault(f, []).append({"value": str(ed["value"]), "from": ed.get("from"), "kind": "human", "doc": f"승인자 {approver}",
                                     "section": "-", "page": 0, "quote": ed["reason"]})
        # v3.4 항목 5: 출처는 코드가 거친 경로로 정한다(결정 입력에 basis를 넣어도 쓰지 않음)
        edits.append({"field": f, "old": old, "new": str(ed["value"]), "from": ed.get("from"), "reason": ed["reason"],
                      "overrides_source": overrides, "basis": BASIS_REVIEWER, "path": "직접 입력"})
    given = {r["issue_id"]: r for r in decision.get("resolutions", []) if r.get("issue_id")}
    resolutions = {}
    edited = {e["field"] for e in edits}
    # v3.4 항목 3: 수정 이름이 아니라 '수정 후 조건표가 검토 기간에 실제로 쓰이는 날에 무슨 값을 내는지'로 검사한다
    chk = _ApplyCheck(s, tl, edits)
    for i in s["resolution"]["issues"]:
        if i["level"] != "blocker":
            continue
        r = given.get(i["id"])
        if i["concept"] == "missing_field":
            f = next((k for k, ko in FIELD_KO.items() if f"'{ko}'" in i["message"]), None)
            if f in edited:
                why = chk.uncovered([f])
                if why:
                    errs += [f"판단 보류 사항 미해소: {w} (issue_id={i['id']})" for w in why]
                continue
        if i.get("fields") and set(i["fields"]) & edited and i["concept"] != "mfn":
            # 해당 값을 승인자가 근거와 함께 직접 입력했으면 해소(v3.3: 메모로는 해소할 수 없는 항목도 이 경로로는 진행 가능).
            # v3.4 항목 3: 걸린 필드 중 검토 기간에 쓰이는 필드 모두가, 쓰이는 모든 날에 이번 수정값으로 적용돼야 해소.
            #   캐치업·성과보수율 제약 보류는 한쪽만 고쳐도 아래 공통 제약 검사를 통과하면 해소.
            why = [] if set(i["fields"]) == {"catchup", "carry"} else chk.uncovered(i["fields"])
            if not why:
                what = "요율" if all(str(f).startswith("mgmt_rate") for f in i["fields"]) else "값"
                # v3.4 항목 5: 이 해소는 위 수정값이 대신한다(판단 건수에 따로 넣지 않음). covered_by = 걸린 필드 중 이번에 실제로 입력한 필드만
                resolutions[i["id"]] = {"note": f"승인자가 해당 {what}을 직접 입력(수정 기록 참조)", "basis": BASIS_REVIEWER,
                                        "path": "직접 입력으로 해소", "covered_by": [f for f in i["fields"] if f in edited]}
                continue
            note = ((r or {}).get("note") or "").strip()
            if i.get("resolvable") is False or not note:
                errs += [f"판단 보류 사항 미해소: {i['message'][:80]}… — {w} (issue_id={i['id']})" for w in why]
                continue
            # 메모로 해소할 수 있는 항목(읽지 못한 요율 문장 등)은 근거 메모가 있으면 아래 기존 경로로 판단
        if i.get("resolvable") is False:
            # 자료 자체가 맞지 않거나(분배 이력 불일치 등) 이 도구가 처리하지 않는 항목(보수 면제·투자 제외권·성립 불가 산식·
            # 누락 계약서 등, v3.3)은 메모로 넘어갈 수 없다 → 자료를 보완해 다시 실행하거나, 값 항목이면 근거와 함께 값을 직접 입력
            hint = (f" 또는 {', '.join(FIELD_KO.get(f, f) for f in i['fields'])} 값을 근거와 함께 직접 입력" if i.get("fields") else "")
            errs.append(f"메모로 해소할 수 없는 판단 보류: {i['message']} → 보류(자료 요청) 또는 반려 후 자료를 보완해 다시 실행{hint}")
            continue
        if i["concept"] == "mfn":
            # MFN은 '행사 여부'와 '근거 자료'를 따로 받는다(2026-12 외부 검증 B).
            # v3.1: 근거는 문장이 아니라 실제 파일 + 쪽(또는 조항) + 그 안의 원문 인용으로 받고 코드가 대조한다(재평가 5절 mfn, 평가자 보완 ⑤C).
            ex = (r or {}).get("mfn_exercised")
            if ex not in ("yes", "no"):
                errs.append(f"MFN 판단 미해소: 행사 여부(yes/no)가 필요함 (issue_id={i['id']})"); continue
            rec, why = _check_mfn_evidence(s, (r or {}).get("evidence"), approver, ex)
            if why:
                errs += [f"MFN 판단 미해소: {w} (issue_id={i['id']})" for w in why]; continue
            if ex == "yes" and not ({"mgmt_rate_ip", "mgmt_rate_post"} & edited):
                errs.append("MFN 행사: 다른 투자자 조건으로 바뀐 관리보수율을 수정값(근거 포함)으로 입력해야 함"); continue
            applies = None
            if ex == "yes":
                # v3.4 항목 3: 행사 요율은 기간 중간부터 적용될 수 있으므로, 검토 기간에 그 요율이 쓰이는 날 중 하루라도 적용되면 통과.
                # '쓰이는 날이 없으면 기간 전체로 검사' 예외는 쓰지 않는다(쓰이지도 않는 요율만 고친 경우도 거부).
                applies, why = chk.mfn_applies(sorted({"mgmt_rate_ip", "mgmt_rate_post"} & edited))
                if why:
                    errs += [f"MFN 판단 미해소: {w} (issue_id={i['id']})" for w in why]; continue
            # v3.4 항목 5: 근거 파일을 코드가 대조해 통과 → 원문 검증. 행사면 입력 요율의 적용 시작일과 확인서 증명 기간은
            # 이 도구가 대조하지 않으므로 그 사실을 '미확인'으로 남긴다(행사 요율 값 자체는 위 수정값 = 검토자 판단).
            unv = ([{"basis": BASIS_UNVERIFIED, "path": "대조 안 함", "what": "행사 요율의 적용 시작일과 확인서 증명 기간의 일치",
                     "en": "the start date of the elected rate was not checked against the period covered by the election confirmation"}]
                   if ex == "yes" else [])
            resolutions[i["id"]] = {"note": f"MFN {'행사' if ex == 'yes' else '미행사'} — 근거: {rec['file']} {rec['where']} \"{rec['quote'][:80]}\"",
                                    "mfn_exercised": ex, "evidence": rec, **({"mfn_rate_applies": applies} if applies else {}),
                                    "basis": BASIS_VERIFIED, "path": "근거 파일 대조", **({"unverified": unv} if unv else {})}
            continue
        note = ((r or {}).get("note") or "").strip()
        if not note:
            errs.append(f"판단 보류 사항 미해소: {i['message']} (issue_id={i['id']})"); continue
        if _is_unconfirmed(note):
            errs.append(f"판단 보류 사항 미해소: 메모 '{note}'은(는) 확인 결과가 아님 (issue_id={i['id']})"); continue
        resolutions[i["id"]] = {"note": note, "basis": BASIS_REVIEWER, "path": "메모"}      # v3.4 항목 5: 메모 글과 무관하게 메모 경로
    missing = [f for f in FIELD_KO if f not in tl]
    if missing:
        errs.append("조건표에 값이 없는 항목: " + ", ".join(FIELD_KO[f] for f in missing))
    # v3.4 항목 3: 수정 후 조건표 전체의 공통 검사(분배 유무와 관계없이) — 쓰이는 날에 값이 없는 필드, 값 제약 위반
    errs += [e for e in chk.common() if e not in errs]
    if errs:
        return None, errs
    return {"timeline": tl, "approver": approver, "approved_at": datetime.now().isoformat(timespec="seconds"),
            "mode": s["mode"], "edits": edits, "resolutions": [{"issue_id": k, **v} for k, v in resolutions.items()],
            "comment": decision.get("comment", ""), "documents": [{k: d[k] for k in ("doc_id", "kind", "sha256")} for d in s["docs"]],
            "docset_hash": docset_hash(s["docs"]),
            "statements": [{"period": x["quarter"]["period"], "source": x["quarter"]["source"], "sha256": x.get("sha256")} for x in s["statements"]],
            "issues_at_approval": [i["id"] for i in s["resolution"]["issues"] if i["level"] == "blocker"],
            "periods_reviewed": [x["quarter"]["period"] for x in s["statements"]],
            # v3.1 재사용 범위: 투자자 + 이번 실행이 문서에서 정한 조건표(사람 수정 전) 지문 + 계산 규칙 버전
            "investor": _inv(s), "terms_hash": terms_hash(s["resolution"]["timeline"]), "rules_version": RULES_VERSION,
            "run_id": s["run_id"]}, []


ALLOWED = {"post_ip_basis": {"invested_capital", "commitment"}, "day_count": {360, 365}}

# v3.4 항목 5: 판단 출처 값(report.py가 같은 값으로 읽는다)
BASIS_VERIFIED, BASIS_REVIEWER, BASIS_UNVERIFIED = "원문 검증", "검토자 판단", "미확인"

# '확인하지 못했다'는 뜻의 메모는 해소 근거가 아니다(2026-12 외부 검증 B: '근거 자료 미확인'으로 MFN이 해소되던 문제)
_UNCONFIRMED = ("미확인", "확인 안", "확인되지 않", "확인 못", "확인하지 못", "모름", "모르겠", "unknown", "unverified",
                "not verified", "not confirmed", "unconfirmed", "tbd", "to be confirmed",
                "자료 없음", "근거 없음", "근거자료 없음", "no evidence", "no document", "n/a")      # v3.1: '자료 없음'으로 MFN이 승인되던 문제(재평가 5절)


def _check_mfn_evidence(s: S, evid, approver: str, exercised: str):
    """MFN 근거 자료 대조. 반환 (기록, 문제 목록).
    요구: 파일(지문 기록) · 쪽 또는 조항 · 그 위치에 실제로 있는 원문 인용 · 파일 안에 이 펀드 식별자와 이 투자자 이름.
    계약 문서(사이드레터 등) 자체는 '행사 여부'의 근거가 아니므로 받지 않는다. 법적 효력 판단은 승인자의 몫으로 남긴다."""
    import hashlib
    from .docs import read_document
    from .extract import _section_matches, _sentences, locate
    if not isinstance(evid, dict):
        return None, [f"근거는 파일·쪽(또는 조항)·원문 인용으로 지정해야 함 — '{evid}'은(는) 근거 자료가 아님"]
    f, quote = str(evid.get("file") or "").strip(), str(evid.get("quote") or "").strip()
    page, section = evid.get("page"), str(evid.get("section") or "").strip()
    if not f:
        return None, ["근거 파일이 지정되지 않음"]
    p = Path(f)
    if not p.is_absolute():
        p = Path(s["fund_dir"]) / p
    if not p.is_file():
        return None, [f"근거 파일을 찾을 수 없음: {f}"]
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    if sha in {d["sha256"] for d in s.get("docs", [])}:
        return None, [f"{p.name}은(는) 계약 문서 자체임 — MFN 선택권의 존재가 아니라 행사 여부를 보여 주는 별도 자료가 필요함"]
    if sha in {x.get("sha256") for x in s.get("statements", [])} | set((s.get("input_manifest") or {}).values()):
        # v3.2: 이 실행의 입력 문서(분기 보고서 등)는 MFN 행사 여부의 근거가 아니다(재검증 결함 4: 보고서의 'Currency: USD'가 근거로 통과)
        return None, [f"{p.name}은(는) 이 실행의 입력 문서(분기 보고서·계약 문서)임 — MFN 행사 여부를 보여 주는 별도 자료가 필요함"]
    if not quote or _is_unconfirmed(quote):
        return None, ["근거 문장(원문 인용)이 필요함"]
    if page in (None, "") and not section:
        return None, ["근거가 있는 쪽 또는 조항을 지정해야 함"]
    try:
        doc = read_document(p)
    except Exception as e:
        return None, [f"근거 파일을 읽지 못함: {type(e).__name__}"]
    why = []
    fund_ref = _fund_reference(_rt(s)["docs"]) or ""
    # v3.4(항목 1): 확인 대상·참조·펀드·확인일을 머리말의 '역할별 줄'에서 읽는다. 본문 어디에 이름이 있는지로 판정하지 않는다
    #   (v3.3까지는 참조란(cc)에만 이름이 있어도 통과했다). 식별자는 낱말 경계를 지켜 비교(v3.2: F16 ≠ F160).
    hd = _evidence_header(p)
    if not fund_ref:
        why.append("계약서에서 펀드 식별자를 찾지 못해 근거 파일의 귀속을 확인할 수 없음")
    elif not hd["funds"]:
        why.append(f"근거 파일 머리말에 이 펀드 식별자({fund_ref})가 없음")
    elif {f.upper() for f in hd["funds"]} != {fund_ref.upper()}:
        why.append(f"근거 파일 머리말의 펀드 식별자({', '.join(sorted(hd['funds']))})가 이 펀드 식별자({fund_ref})와 다름")
    why += _subject_problems(hd, _inv(s))
    if not hd["date"]:
        why.append("근거 파일 머리말에 확인일(Date: YYYY-MM-DD)이 없음 → 어느 날짜까지 증명하는지 알 수 없음")
    hits = locate(quote, doc)
    if page not in (None, ""):
        try:
            hits = [c for c in hits if c.page == int(page)]
        except (TypeError, ValueError):
            hits = []
    if section:
        hits = [c for c in hits if _section_matches(section, c.section)]
    if not hits:
        why.append("지정한 위치에서 근거 문장(원문 인용)을 찾지 못함")
    else:
        # v3.2 근거의 '내용'이 결정을 뒷받침하는지(재평가 결함 4·재검증 결함 4):
        #   ① 인용이 들어 있는 문장 전체가 MFN(most favoured nation) 선택권의 행사에 관한 문장이어야 하고
        #   ② 그 문장이 말하는 방향(행사함/행사하지 않음)이 승인자의 결정과 같아야 한다.
        #   인용 일부만 잘라 뜻을 뒤집지 못하게, 인용이 아니라 원문 문장 전체로 판정한다. 방향을 읽을 수 없으면 받지 않는다.
        sent = _evidence_sentence(hits[0].text, quote, _sentences)
        stance = mfn_stance(sent)
        # v3.3: 인용한 문장 하나가 아니라 근거 파일의 MFN 행사·철회 문장 전부를 본다(유리한 문장만 골라 인용하지 못하게).
        #       형식 밖 문장이 하나라도 있거나 문장끼리 방향이 다르면 판단 불가.
        doc_sents = _mfn_document_sentences(doc, _sentences)
        odd = [x for x in doc_sents if mfn_stance(x) in ("unclear", "unrelated")]
        dirs = {mfn_stance(x) for x in doc_sents} - {"unclear", "unrelated"}
        if odd:
            why.append(f"근거 파일에 정형 확인 문장이 아닌 MFN 행사·철회(또는 확인 내용 변경) 문장이 있음(\"{odd[0][:110]}\") → 이 도구는 정형 문장만 판정함, 수기 검토 필요")
        elif len(dirs) > 1:
            why.append("근거 파일 안의 문장들이 MFN 행사 여부를 서로 다르게 말함 → 판단 불가(수기 검토 필요)")
        elif stance == "unrelated":
            why.append("근거 문장이 MFN 선택권의 행사 여부에 관한 문장이 아님")
        elif stance == "unclear":
            why.append("근거 문장에서 MFN 행사 여부(행사함/행사하지 않음)를 읽을 수 없음 — 이 도구는 정형 확인 문장만 판정함"
                       "(예: 'The Investor confirms that it has [not] exercised its most favoured nation election under the Side Letter.')")
        elif stance != exercised:
            why.append(f"근거 문장은 MFN을 '{'행사했다' if stance == 'yes' else '행사하지 않았다'}'고 하는데 승인 입력은 "
                       f"'{'행사' if exercised == 'yes' else '미행사'}'임 → 근거와 결정이 서로 다름")
    cov = _evidence_coverage(s, hd["date"], mfn_period(sent) if hits else None, exercised)
    why += cov["problems"]
    if why:
        return None, why
    where = (f"p.{page}" if page not in (None, "") else "") + (f" {section}" if section else "")
    return {"file": p.name, "path": str(p), "sha256": sha, "page": page, "section": section or None, "where": where.strip(),
            "quote": quote, "sentence": sent, "stance": stance, "exercised": exercised, "fund": fund_ref, "investor": _inv(s),
            "confirmed_by": approver,
            # v3.4: 근거 문장을 '누구에 대해·어느 펀드·언제 확인·어느 기간'에 연결한다
            "subject": "; ".join(hd["subject"]), "cc": hd["cc"], "confirmed_on": hd["date"],
            "covers_from": cov["covers_from"], "covers_to": cov["covers_to"],
            "required_from": cov["required_from"], "required_to": cov["required_to"]}, []


_HEAD_ROLE = re.compile(r"^(investor|to|cc|copy to|re|date|fund)\s*:\s*(.*)$", re.I)


def _evidence_header(path) -> dict:
    """근거 파일 머리말을 역할별로 나눈다. 확인 대상 = Investor:/To:, 참조 = cc:/Copy to:, 관련 서류 = Re:(확인 대상 아님)."""
    from .resolve import doc_header, _HEADER_ID
    out = {"subject": [], "cc": [], "related": [], "date": None, "funds": set()}
    for ln in doc_header(path):
        for m in _HEADER_ID.finditer(ln):
            out["funds"].add(next(g for g in m.groups() if g))
        m = _HEAD_ROLE.match(ln.strip())
        if not m:
            continue
        role, val = m.group(1).lower(), m.group(2).strip()
        if role in ("investor", "to"):
            out["subject"].append(val)
        elif role in ("cc", "copy to"):
            out["cc"] += [x.strip() for x in re.split(r";|\s+and\s+", val) if x.strip()]
        elif role == "re":
            out["related"].append(val)
        elif role == "date":
            d = re.fullmatch(r"(\d{4}-\d{2}-\d{2})", val)
            out["date"] = d.group(1) if d and _valid_date(d.group(1)) else None
    return out


def _subject_problems(hd: dict, target: str) -> list[str]:
    """확인 대상(Investor:/To:)이 검토 대상과 같은 투자자·클래스인지. 참조란·관련 서류의 이름은 확인 대상이 아니다."""
    from .resolve import match_party
    rels = [(x, match_party(x, target)) for x in hd["subject"]]
    if any(r == "same" for _, r in rels):
        return []
    in_cc = any(match_party(x, target) == "same" for x in hd["cc"])
    if not rels:
        return ["근거 파일에 확인 대상(Investor:/To:)이 없음" + (" — 검토 대상은 참조란(cc)에만 있음" if in_cc else "")]
    if in_cc:
        return [f"검토 대상은 참조란(cc)에만 있음 — 확인 대상 '{rels[0][0]}'는 검토 대상 '{target}'과 다름 → 이 확인서는 검토 대상에 대한 확인이 아님"]
    if any(r == "unclear" for _, r in rels):
        return [f"확인 대상 '{rels[0][0]}'만으로는 검토 대상 '{target}'과 같은 투자자·클래스인지 정할 수 없음 → 대상을 특정한 확인서 필요"]
    return [f"확인 대상 '{rels[0][0]}'가 검토 대상 '{target}'과 다름 → 다른 투자자에 대한 확인서"]


def _valid_date(t) -> bool:
    try:
        to_date(t)
        return True
    except Exception:
        return False


def _review_window(s) -> tuple[str | None, str | None]:
    """이 실행이 증명해야 하는 기간: 의뢰 범위(지정 시) 또는 받은 보고서 전체 기간(미지정 시)."""
    sc = s.get("scope") or {}
    if sc.get("period_start") and sc.get("period_end"):
        return sc["period_start"], sc["period_end"]
    qs = [x["quarter"] for x in s.get("statements", [])]
    return (qs[0]["start"], qs[-1]["end"]) if qs else (None, None)


def _evidence_coverage(s, confirmed_on, period, exercised) -> dict:
    """확인서가 증명하는 기간 = [문장에 적힌 시작, min(문장에 적힌 끝, 확인일)].
    문장에 기간이 없거나 'for the period under review'면 끝 = 확인일(그날까지의 사실만 증명).
    미행사(no)는 이 실행이 증명해야 할 기간 전체를 덮어야 한다. 행사(yes)는 기간을 기록만 한다
    (사람이 넣은 요율의 적용 분기와 대조하지 않음 — 한계, review.md에 표시)."""
    from datetime import timedelta
    req_from, req_to = _review_window(s)
    out = {"covers_from": None, "covers_to": None, "required_from": req_from, "required_to": req_to, "problems": []}
    if not confirmed_on:
        return out
    p_from, p_to = (period or {}).get("from"), (period or {}).get("to")
    cov_to = min(p_to, confirmed_on) if p_to else confirmed_on
    out.update(covers_from=p_from, covers_to=cov_to)
    if exercised != "no" or not req_to:
        return out
    if p_to and p_to > confirmed_on and req_to > confirmed_on:
        out["problems"].append(f"확인서는 {confirmed_on}자인데 문장은 {p_to}까지를 말함 → 확인일 이후 기간은 증명 못함"
                               "(그 기간이 끝난 뒤에 쓴 확인서가 필요)")
    gaps = []
    if p_from and req_from and p_from > req_from:
        gaps.append((req_from, str(to_date(p_from) - timedelta(days=1))))
    if cov_to < req_to:
        gaps.append((str(to_date(cov_to) + timedelta(days=1)), req_to))
    for a, b in gaps:
        qs = [x["quarter"]["period"] for x in s.get("statements", []) if x["quarter"]["start"] <= b and x["quarter"]["end"] >= a]
        out["problems"].append(
            f"MFN 미행사 확인서({confirmed_on}자)는 {p_from or '처음'}부터 {cov_to}까지만 뒷받침함 → 미확인 기간 {a}~{b}"
            + (f"({', '.join(qs)})" if qs else "")
            + f" → 필요 자료: {b} 이후 날짜로 {a}~{b} 동안 MFN을 행사하지 않았음을 명시한 확인서"
              f"(예: '… has not exercised its most favoured nation election under the Side Letter for the period from {req_from} to {req_to}.')")
    return out


_MFN = re.compile(r"most[\s\-]+favou?red[\s\-]+nation|\bMFN\b", re.I)
# MFN '행동'을 말하는 낱말(명사 election은 제외): 이런 낱말이 있는 MFN 문장만 근거 파일 전체 대조의 대상이다
_MFN_ACT = re.compile(r"\b(exercis\w*|elect(?:s|ed|ing)?|withdr\w*|revok\w*|revoc\w*|rescind\w*|rescission|waiv\w*|declin\w*|invok\w*|"
                      r"terminat\w*|cancel\w*|reinstat\w*|renounc\w*|surrender\w*|opt(?:s|ed)?\s+out)\b", re.I)
# v3.3 정형 확인 문장(2026-12-13 재검증 정정서 3절). 낱말 몇 개를 찾던 v3.2 방식은 '행사했고 철회하지 않았다'를 미행사로,
# '행사했다가 철회했다'·'행사할 수 있다'를 행사로 읽었다. 이제는 아래 형식에 정확히 맞는 문장만 판정하고 나머지는 '판단 불가'(재요청)다.
_SUBJ = r"(?:the investor(?: hereby)? confirms that (?:it|the investor)|the investor)"
_OBJ = r"(?:its|the) most favoured nation (?:election|right|rights|option)"
# v3.4: 증명 기간을 명시하는 세 형식만 추가(날짜는 YYYY-MM-DD만). 그 밖의 표현은 여전히 판단 불가.
_ISO = r"\d{4}-\d{2}-\d{2}"
_TAIL = (r"(?: under (?:the|its) side letter)?"
         r"(?: (?:(?:for|in respect of) the (?:period under review|review period)"
         rf"|for the period from (?P<pfrom>{_ISO}) to (?P<pto>{_ISO})|for the period ended (?P<pend>{_ISO})|through (?P<pthru>{_ISO})))?"
         r"(?: (?:on|with effect from) (?:\d{4}-\d{2}-\d{2}|\d{1,2} [a-z]+ \d{4}))?")
_KEPT = (r"(?:,? and (?:has not (?:withdrawn|revoked|rescinded)|did not (?:withdraw|revoke|rescind)) (?:that|the|its|such) election"
         r"|,? and there has been no (?:withdrawal|revocation) of (?:that|the|its|such) election)?")
_MFN_YES = re.compile(rf"^{_SUBJ} (?:has )?exercised {_OBJ}{_TAIL}{_KEPT}$")
_MFN_NO = re.compile(rf"^{_SUBJ} (?:(?:has not|has never) exercised|did not exercise|(?:has )?declined|declines) {_OBJ}{_TAIL}"
                     r"(?:,? and does not intend to exercise (?:it|that election|such election))?$")


def _mfn_norm(sentence: str) -> str:
    s = " ".join(str(sentence or "").split()).lower()
    s = re.sub(r"^\(?\d+[.)]\s*", "", s)                            # 문단 번호
    s = re.sub(r"most[\s\-]+favou?red[\s\-]+nation", "most favoured nation", s)
    s = re.sub(r"\bmfn\b", "most favoured nation", s)
    return re.sub(r"\s*[.;]\s*$", "", s)


def mfn_stance(sentence: str) -> str:
    """문장이 MFN 선택권 행사에 대해 말하는 방향: yes(행사함) / no(행사하지 않음) / unclear(판단 불가) / unrelated(MFN 언급 없음).
    v3.3: 정형 확인 문장만 판정한다(위 _MFN_YES·_MFN_NO). 조건·가능·예정·철회·다른 투자자 등 형식 밖의 문장은 모두 unclear
    → 승인 입력은 거부되고 다시 요청된다(수기 검토). 잘못 읽어 완료하는 것보다 판정하지 않는 쪽을 택한다."""
    if not _MFN.search(sentence or ""):
        return "unrelated"
    n = _mfn_norm(sentence)
    for stance, rx in (("yes", _MFN_YES), ("no", _MFN_NO)):
        m = rx.match(n)
        if m:
            # v3.4: 명시 기간의 날짜가 실제 날짜가 아니거나 시작이 끝보다 늦으면 판정하지 않는다
            return stance if _period_of(m) is not False else "unclear"
    return "unclear"


def _period_of(m):
    """정형 문장 매치에서 명시 기간 → {'from','to'} / 기간 표현 없음 → None / 날짜 오류·순서 오류 → False."""
    g = m.groupdict()
    frm, to = g.get("pfrom"), g.get("pto") or g.get("pend") or g.get("pthru")
    if not to:
        return None
    if not _valid_date(to) or (frm and (not _valid_date(frm) or frm > to)):
        return False
    return {"from": frm, "to": to}


def mfn_period(sentence: str) -> dict | None:
    """정형 MFN 확인 문장에 명시된 증명 기간. 없거나 판정 불가 문장이면 None."""
    n = _mfn_norm(sentence)
    for rx in (_MFN_YES, _MFN_NO):
        m = rx.match(n)
        if m:
            p = _period_of(m)
            return p or None
    return None


# MFN을 직접 말하지 않아도 확인 내용을 뒤집을 수 있는 문장(예: "This confirmation is withdrawn.")
_REVERSAL = re.compile(r"\b(withdr\w*|revok\w*|revoc\w*|rescind\w*|rescission|cancel\w*|terminat\w*|void\w*|supersed\w*|retract\w*|"
                       r"notwithstanding)\b", re.I)


def _mfn_document_sentences(doc, splitter) -> list[str]:
    """근거 파일 안에서 대조할 문장 전부: MFN에 관한 '행동'을 말하는 문장 + 확인 내용을 뒤집을 수 있는 문장
    (제목·머리말처럼 행동 낱말이 없는 줄은 제외)."""
    out = []
    for c in doc.clauses:
        for sn in splitter(c.text):
            sn = " ".join(sn.split())
            if (_MFN.search(sn) and _MFN_ACT.search(sn)) or _REVERSAL.search(sn):
                out.append(sn)
    return out


def _evidence_sentence(clause_text: str, quote: str, splitter) -> str:
    norm = lambda t: " ".join(str(t).split()).lower()
    q = norm(quote)
    for sn in splitter(clause_text):
        if q in norm(sn):
            return " ".join(sn.split())
    return " ".join(clause_text.split())            # 인용이 여러 문장에 걸치면 조항 전체로 판정


def _is_unconfirmed(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in _UNCONFIRMED)


def _input_changes(s: S) -> list[str]:
    """승인 대기 중 입력이 바뀌었는지: 실행 시작과 같은 규칙으로 두 폴더를 다시 읽어 파일 추가·삭제·교체를 모두 본다(v3.1, 재평가 4.3).
    v3는 이미 읽은 경로의 지문만 비교해 새로 들어온 파일(예: 변경계약 No.2)을 놓쳤다."""
    before, now = s.get("input_manifest") or {}, input_manifest(s["fund_dir"])
    out = [f"추가 {k}" for k in sorted(set(now) - set(before))]
    out += [f"삭제 {k}" for k in sorted(set(before) - set(now))]
    out += [f"교체 {k}" for k in sorted(set(now) & set(before)) if now[k] != before[k]]
    return out


def hold_request(s: S, decision: dict) -> dict:
    """보류 결정 → 운용사에 보낼 자료 요청 항목. 값이 빈 조건과 미해소 판단 보류를 그대로 옮긴다(LLM이 쓰지 않음)."""
    tl = s["resolution"]["timeline"]
    items = []
    for f, ko in FIELD_KO.items():
        if f not in tl:
            items.append({"field": f, "label": ko, "ask": f"{ko}에 관한 근거 조항(문서명·조항 번호)과 적용 값"})
    for i in s["resolution"]["issues"]:
        if i["level"] == "blocker" and i["concept"] != "missing_field":
            items.append({"field": None, "label": "판단 보류", "ask": i["message"]})
    # v3.4: 직전 승인 입력에서 MFN 확인서가 기간을 덮지 못해 거부됐다면, 부족한 기간과 필요한 증빙을 그대로 요청 항목으로 옮긴다
    items += [{"field": None, "label": "MFN 증빙 기간 부족", "ask": e} for e in s.get("approval_errors", []) if "미확인 기간" in e]
    items += [{"field": None, "label": "승인자 요청", "ask": q} for q in decision.get("questions", []) if q]
    when = datetime.now().isoformat(timespec="seconds")
    L = [f"# {s['fund_id']} 운용사 자료 요청 (보수 검증 보류)", "",
         f"- 작성: {decision.get('approver')} · {when} · 문서 지문 {docset_hash(s['docs'])[:12]}…",
         f"- 검토 대상 분기: {', '.join(x['quarter']['period'] for x in s['statements'])}",
         "- 아래 항목의 근거가 확인되지 않아 보수 재계산을 보류했습니다. 회신 자료를 받으면 같은 펀드로 다시 실행합니다.", "",
         "## 요청 항목", ""]
    L += [f"{n}. [{it['label']}] {it['ask']}" for n, it in enumerate(items, 1)]
    if decision.get("comment"):
        L += ["", "## 승인자 메모", "", decision["comment"]]
    L += ["", "## 이미 확인된 조건 (참고)", ""]
    L += [f"- {FIELD_KO[f]}: {v[-1]['value']} ← {v[-1].get('doc')} {v[-1].get('section')}" for f, v in tl.items() if f in FIELD_KO]
    return {"items": items, "approver": decision.get("approver"), "at": when, "letter_md": "\n".join(L) + "\n"}


def _reuse(s: S, hit: dict):
    """기존 조건 승인을 '다시 묻지 않기'에만 쓴다(v3.1, 재평가 4.2).
    계산에 쓰는 조건표는 저장된 것이 아니라 이번 실행이 문서에서 정한 조건표에 사람 수정값을 다시 얹어 새로 만든다.
    사람 수정값은 같은 투자자·같은 계약 문서·AI가 같은 값을 다시 읽은 경우(= 조건표 지문 일치)에만 재적용된다.
    다시 만든 조건표가 승인 당시 조건표와 다르면 재사용하지 않는다."""
    dec = {"approver": hit["approver"], "comment": hit.get("comment", ""),
           "edits": [{"field": e["field"], "value": e["new"], "from": e.get("from"), "reason": e["reason"], "confirmed": True}
                     for e in hit.get("edits", [])], "resolutions": []}
    rec, errs = _apply_decision(s, dec)
    if errs or terms_hash(rec["timeline"]) != terms_hash(hit["timeline"]):
        return None
    aid = ApprovalMemory.record_id(s["fund_id"], hit)          # v3.4 항목 4: 재사용한 조건 승인의 고유 ID(예전 기록은 고정 legacy ID)
    return {**rec, "approver": hit["approver"], "approved_at": hit["approved_at"], "version": hit["version"], "approval_id": aid,
            "reused_from_version": hit["version"], "reused_from_id": aid, "reused_in_run": s["run_id"], "mode": hit.get("mode", rec["mode"])}


DECISION_KO = {"approve": "승인", "hold": "보류", "reject": "반려"}


def decision_key(decision: dict) -> dict:
    """결정 비교용 핵심 내용(v3.4 항목 4): 종류·승인자·수정값·해소 내용. 메모(comment)·질문은 비교하지 않는다."""
    return {"decision": (decision.get("decision") or "").strip().lower(), "approver": (decision.get("approver") or "").strip(),
            "edits": decision.get("edits") or [], "resolutions": decision.get("resolutions") or []}


def _applied(decision: dict) -> dict:
    return {**decision_key(decision), "at": datetime.now().isoformat(timespec="seconds")}


def approve(s: S):
    scripted = s["mode"] == "scripted"
    mem = ApprovalMemory(s["memory_dir"], scripted=scripted)          # 평가 모드 승인은 별도 저장소
    dh = docset_hash(s["docs"])
    inv, th = _inv(s), terms_hash(s["resolution"]["timeline"])
    hit = mem.lookup(s["fund_id"], dh, investor=inv, thash=th, rules_version=RULES_VERSION)
    prev = mem.latest_for(s["fund_id"], inv)
    blockers = [i for i in s["resolution"]["issues"] if i["level"] == "blocker"]
    evs = []
    # 승인 재사용 조건(v3.1): 펀드·투자자·계약 문서 지문·이번 실행 조건표 지문·계산 규칙 버전이 모두 같고, 이번 실행 판단 보류 0건.
    # 판단 보류를 먼저 본다. 기존 승인이 있어도 새로 생긴 보류 사유(예: 최종 분배 → 클로백)를 건너뛰지 않는다.
    if hit and not s.get("approval_errors"):
        if s.get("supersedes"):
            # v3.2: 승인 대기 중 입력이 바뀌어 다시 시작한 차수에서는, 문서가 예전에 승인된 상태로 되돌아왔더라도 자동 재사용하지 않고
            # 반드시 사람에게 다시 묻는다(변경이 있었다는 사실 자체를 승인자가 알아야 한다 — 재평가 6절 '문서 변경 시 새로운 승인 요청')
            evs.append(ev("approve", "Memory", f"같은 조건의 승인 v{hit['version']}이 있으나, 이 실행은 승인 대기 중 입력 변경으로 다시 시작한 차수 "
                          f"{s.get('revision')} → 자동 재사용하지 않고 다시 승인 받음", "!"))
        elif blockers:
            evs.append(ev("approve", "Memory", f"같은 조건의 승인 v{hit['version']}이 있으나 이번 실행에 판단 보류 {len(blockers)}건 → 재사용하지 않고 다시 승인 받음", "!"))
        elif hit.get("mode") == "scripted" and not scripted:
            evs.append(ev("approve", "Memory", f"기존 승인 v{hit['version']}은 평가 모드(스크립트) 승인 → 사람 실행에는 재사용하지 않고 사람 승인 받음", "!"))
        else:
            rec = _reuse(s, hit)
            if rec is None:
                evs.append(ev("approve", "Memory", f"승인 v{hit['version']}의 조건표를 이번 실행 조건표로 다시 만들 수 없음 → 재사용하지 않고 다시 승인 받음", "!"))
            else:
                return {"approval": rec, "approval_errors": [],
                        "terms_source": f"장기 메모리 v{hit['version']} 재사용" + ("(스크립트)" if scripted else ""),
                        "events": [ev("approve", "Memory", f"투자자·계약 문서(지문 {dh[:10]}…)·조건표(지문 {th[:10]}…)·계산 규칙 {RULES_VERSION}이 모두 같은 "
                                      f"승인 v{hit['version']}(승인자 {hit['approver']}, {hit['approved_at']}) → 재승인 생략. "
                                      f"계산은 이번 실행이 정한 조건표로 함" + (f"(사람 수정 {len(rec['edits'])}건 재적용)" if rec["edits"] else ""), "✓")]}
    why = None
    if prev and not hit:
        why = ("계약 문서 묶음이 바뀜" if prev["docset_hash"] != dh else "문서에서 읽은 조건이 승인 당시와 다름" if prev.get("terms_hash") != th
               else "계산 규칙이 바뀜" if prev.get("rules_version") != RULES_VERSION else "재사용 조건 불일치")
        evs.append(ev("approve", "Memory", f"이 투자자의 이전 승인 v{prev['version']}: {why} → 그대로 쓰지 않고 새로 승인 받음"
                      + (f"(이전 사람 수정 {len(prev.get('edits', []))}건은 승인 요청서에 참고로 표시)" if prev.get("edits") else ""), "!"))
    if scripted:
        if blockers:
            return {"status": "needs_human", "stop_reason": "판단 보류 사항: " + " / ".join(b["message"] for b in blockers),
                    "events": evs + [ev("approve", "Human-in-the-loop", f"평가 모드(스크립트 승인자): 판단 보류 {len(blockers)}건은 스크립트가 대신 판단하지 않음 → 사람 검토로 종료", "✗")]}
        rec, errs = _apply_decision(s, {"approver": "스크립트 승인자(평가 모드)", "comment": "검증 통과 조건표를 그대로 승인"})
        if errs:
            return {"status": "needs_human", "stop_reason": "평가 모드 승인 불가: " + "; ".join(errs),
                    "events": evs + [ev("approve", "Human-in-the-loop", "평가 모드: 조건표 검증 실패 → 사람 검토로 종료: " + "; ".join(errs), "✗")]}
        return {"approval": rec, "terms_source": "신규 승인(저장 대기)(스크립트)",
                "events": evs + [ev("approve", "Human-in-the-loop", "평가 모드: 스크립트 승인자가 조건표 승인 → 계산 완료 후 평가 모드 전용 저장소에 저장 "
                                    "(※ 사람이 실제로 검토한 승인이 아님, 사람 실행에는 쓰이지 않음)", "✓")]}
    request = {"fund_id": s["fund_id"], "run_id": s["run_id"], "timeline": s["resolution"]["timeline"], "issues": s["resolution"]["issues"],
               "notes": s["resolution"]["notes"], "errors": s.get("approval_errors", []),
               "excluded_documents": s["resolution"].get("excluded_documents", []),
               "review_scope": report.scope_view(s),          # v3.4: 의뢰 범위(또는 미지정)와 담당자 확인 사항
               "documents": s["docs"], "docset_hash": dh,
               "statements": [{"period": x["quarter"]["period"], "source": x["quarter"]["source"], "sha256": x.get("sha256")} for x in s["statements"]],
               "investor": inv, "terms_hash": th, "rules_version": RULES_VERSION, "revision": s.get("revision", 1),
               "input_manifest": s.get("input_manifest", {}),
               # v3.4: 이전 승인을 재사용하지 않은 이유를 승인 요청에 남긴다(승인 단계의 이벤트는 승인 대기 중에는 기록되지 않음)
               "previous_approval": ({"version": prev["version"], "rules_version": prev.get("rules_version"), "why": why,
                                      "approver": prev.get("approver"), "edits": prev.get("edits", [])}   # 이전 사람 수정값(참고용, 자동 적용 안 함)
                                     if prev and not hit else None),
               # 재사용하지 못한 이전 사람 수정값은 자동 적용하지 않고 참고로 보여 준다(평가자 보완 ②: 다시 확인받기)
               "previous_edits": ([{**e, "approved_version": prev["version"], "approver": prev["approver"]} for e in prev.get("edits", [])]
                                  if prev and not hit else [])}
    decision = interrupt(request)                     # ← 여기서 그래프가 멈추고, 사람 결정이 오면 재개
    # 승인 대기 중 입력이 바뀌었으면(파일 추가·삭제·교체) 이 승인 요청은 무효 → 이 실행을 '대체됨'으로 닫고
    # 새 차수 실행을 처음부터 시작한다(runner.resume). 결정 내용은 새 조건표에 적용하지 않는다(v3.1, 재평가 4.3·평가자 보완 ③)
    changed = _input_changes(s)
    if changed:
        return {"status": "superseded",
                "stop_reason": f"승인 대기 중 입력 변경({', '.join(changed)}) → 이 승인 요청(실행 {s['run_id']}) 무효, 새 차수 실행으로 다시 수집·판단",
                "events": evs + [ev("approve", "Human-in-the-loop", f"승인 대기 중 입력 변경 감지({', '.join(changed)}) → 옛 조건표 승인 거부, "
                                    "이 실행의 추출·조건표·승인 요청을 모두 무효화하고 새 차수 실행 시작", "✗")]}
    # 결정은 명시적으로 approve / hold / reject 중 하나여야 한다. 빈 값이나 다른 값은 승인으로 보지 않는다(2026-12 외부 검증 B)
    kind = (decision.get("decision") or "").strip().lower()
    if kind not in ("approve", "hold", "reject"):
        return {"approval_errors": [f"결정 값이 올바르지 않음: '{decision.get('decision')}' (approve / hold / reject 중 하나)"],
                "events": evs + [ev("approve", "Human-in-the-loop", f"결정 값 '{decision.get('decision')}'을 알아볼 수 없음 → 다시 승인 요청", "!")]}
    if kind == "hold":
        req = hold_request(s, decision)
        return {"status": "needs_human", "hold_request": req, "applied_decision": _applied(decision),
                "stop_reason": f"승인자 {decision.get('approver', '?')} 보류: 운용사 자료 확인 후 재실행 ({len(req['items'])}개 항목)",
                "events": evs + [ev("approve", "Human-in-the-loop", f"보류({decision.get('approver')}): 확인 필요 {len(req['items'])}개 항목 → "
                                    "운용사 자료 요청서 작성, 계산하지 않고 종료 (승인 기록 저장 안 함)", "!")]}
    if kind == "reject":
        return {"status": "rejected", "applied_decision": _applied(decision),
                "stop_reason": f"승인자 {decision.get('approver', '?')} 반려: {decision.get('comment', '')}",
                "events": evs + [ev("approve", "Human-in-the-loop", f"조건표 반려({decision.get('approver')}): {decision.get('comment', '')} → 종료", "✗")]}
    rec, errs = _apply_decision(s, decision)
    if errs:
        return {"approval_errors": errs,
                "events": evs + [ev("approve", "Human-in-the-loop", "승인 입력 검증 실패 → 다시 승인 요청: " + "; ".join(errs), "!")]}
    msg = f"승인자 {rec['approver']} 승인" + (f", 수정 {len(rec['edits'])}건(" + ", ".join(f"{FIELD_KO[e['field']]} {e['old']}→{e['new']}" for e in rec['edits']) + ")" if rec["edits"] else "") \
        + (f", 판단 보류 {len(rec['resolutions'])}건 해소" if rec["resolutions"] else "") + " → 계산 완료 후 장기 메모리에 저장"
    return {"approval": rec, "approval_errors": [], "terms_source": "신규 승인(저장 대기)", "applied_decision": _applied(decision),
            "events": evs + [ev("approve", "Human-in-the-loop", msg, "✓")]}


def after_approve(s: S):
    if s.get("status") in ("needs_human", "rejected", "superseded"):
        return END
    return "approve" if s.get("approval_errors") else "compute"


def compute(s: S):
    """관리보수(분기별)·성과보수(분배별)·기간 장부를 계산한다.
    검사해야 할 항목(분기 보고서마다 관리보수 1건, 분배 구역마다 성과보수 1건)을 빠짐없이 검사하고, 항목마다 결과를 coverage에 남긴다.
    계산 중 오류가 나도 그 항목을 '차이 없음'으로 두지 않고 error로 기록한다 → report 단계가 완료 여부를 판정(2026-12 외부 검증 A·F)."""
    t = Terms(s["approval"]["timeline"])
    evs, quarters, prev, coverage = [], [], None, []
    qs = [x["quarter"] for x in s["statements"]]
    for q in qs:
        try:
            r = calc.reconcile_quarter(t, q, prev)
        except Exception as e:                                   # 0으로 두지 않고 '검사 실패'로 남긴다
            coverage.append({"item": "관리보수", "key": q["period"], "status": "error", "detail": f"{type(e).__name__}: {e}"})
            evs.append(ev("compute", "T4 보수계산(Python)", f"{q['period']} 재계산 실패({type(e).__name__}) → 이 분기는 검사하지 못함", "✗"))
            prev = q["billed"]["cf_end"]
            continue
        e = r["expected"]
        evs.append(ev("compute", "T4 보수계산(Python)", f"{q['period']} 재계산: 총 {D(e['gross_fee']):,.2f} / 상계 {D(e['offset_applied']):,.2f} / "
                      f"순 {D(e['net_fee']):,.2f} / 분기 말 이월 {D(e['cf_end']):,.2f} (투자기간 {e['ip_days']}일·이후 {e['post_days']}일)"))
        for i in r["integrity"]:
            evs.append(ev("reconcile", "T5 대조(Python)", f"{q['period']} 보고서 자체 점검: {i}", "!"))
        if not r["flag"]:
            evs.append(ev("reconcile", "T5 대조(Python)", f"{q['period']} 청구 4개 항목 모두 허용오차 이내", "✓"))
        else:
            diffs = ", ".join(f"{x['label']} {D(x['diff']):+,.2f}" for x in r["rows"] if x["flag"])
            evs.append(ev("reconcile", "T5 대조(Python)", f"{q['period']} 차이 발견: {diffs}", "!"))
            dg = r["diagnosis"]
            if dg["status"] == "explained":
                evs.append(ev("diagnose", "원인 진단(가설 재계산)", f"{q['period']} 원인 후보(재현됨): {' + '.join(dg['candidates'][0]['ko'])} — 가설 {dg['tried']}개 조합 시험", "!"))
            elif dg["status"] == "ambiguous":
                evs.append(ev("diagnose", "원인 진단(가설 재계산)", f"{q['period']} 원인 확정 불가: 서로 다른 설명 {len(dg['candidates'])}개가 같은 금액을 재현 → 후보 모두 질의 ("
                              + " / ".join(" + ".join(c["ko"]) for c in dg["candidates"]) + ")", "!"))
            else:
                evs.append(ev("diagnose", "원인 진단(가설 재계산)", f"{q['period']} 가설 {dg['tried']}개 조합으로 재현 실패 → 원인 미상, 사람 검토", "✗"))
        quarters.append(r)
        coverage.append({"item": "관리보수", "key": q["period"], "status": "mismatch" if (r["flag"] or r["integrity"]) else "match"})
        prev = q["billed"]["cf_end"]
    # ---- 성과보수: 검토 기간의 분배를 날짜순으로 '모두' 검사한다(1건만 고르던 next() 제거, 2026-12 외부 검증 F)
    dists = sorted(((d, x["quarter"]["period"]) for x in s["statements"] for d in x["distributions"]), key=lambda p: p[0]["date"])
    in_period = {d["date"] for d, _ in dists}
    carries = []
    for dist, period in dists:
        try:
            c = calc.check_carry(t, dist, checked_separately=in_period - {dist["date"]})
        except Exception as e:
            coverage.append({"item": "성과보수", "key": dist["date"], "id": dist.get("id"), "status": "error", "detail": f"{type(e).__name__}: {e}"})
            evs.append(ev("compute", "T4 워터폴(Python)", f"{dist['date']} 성과보수 재계산 실패({type(e).__name__}) → 이 분배는 검사하지 못함", "✗"))
            continue
        c["period"] = period
        c["dist_id"] = dist.get("id")                      # 원문 거래 식별자(보고서 지문 + 시작 줄): 거래 1:1 대조용
        carries.append(c)
        coverage.append({"item": "성과보수", "key": dist["date"], "id": dist.get("id"),
                         "status": "mismatch" if (c["flag"] or c["history_flag"]) else "match"})
        if c["history_flag"]:
            evs.append(ev("compute", "T4 워터폴(Python)", f"{dist['date']} 분배의 과거 분배 이력 불일치: 실제 GP 지급 누계가 모델보다 {D(c['history_gp_diff']):+,.2f} → 별도 확인 항목", "!"))
        if not c["flag"]:
            evs.append(ev("compute", "T4 워터폴(Python)", f"{dist['date']} 성과보수 청구 {D(c['billed']):,.2f} = 누적 워터폴 재계산과 일치", "✓"))
        else:
            cc = c["candidates"]
            why = ("원인 후보: " + cc[0]["ko"][0]) if c["status"] == "explained" else (
                "원인 확정 불가(후보: " + " / ".join(x["ko"][0] for x in cc) + ")" if cc else "원인 미상 → 사람 검토")
            evs.append(ev("diagnose", "T4 워터폴(Python)", f"{dist['date']} 성과보수 차이 {D(c['diff']):+,.2f} (청구 {D(c['billed']):,.2f} vs 재계산 "
                          f"{D(c['expected']['gp_carry']):,.2f}) → {why}", "!"))
    if len(dists) > 1:
        evs.append(ev("compute", "T4 워터폴(Python)", f"검토 기간 분배 {len(dists)}건을 날짜순 누적 워터폴로 모두 검사: " + ", ".join(d["date"] for d, _ in dists)))
    hist = calc.history_ledger(carries)
    if hist["conflicts"]:
        coverage.append({"item": "과거 분배 이력", "key": "일관성", "status": "error", "detail": "; ".join(hist["conflicts"])})
        evs.append(ev("compute", "T4 워터폴(Python)", "과거 분배 이력 장부 불일치 → 판정하지 못함: " + "; ".join(hist["conflicts"]), "✗"))
    elif hist["items"]:
        coverage.append({"item": "과거 분배 이력", "key": "장부", "status": "mismatch" if hist["flagged"] else "match"})
        if hist["flagged"]:
            evs.append(ev("compute", "T4 워터폴(Python)", "과거 분배 이력(중복 제거) 건별 차이: " + ", ".join(f"{x['date']} {D(x['diff']):+,.2f}" for x in hist["flagged"])
                          + f" / 순합 {D(hist['net']):+,.2f}(개별 차이가 있으면 순합과 무관하게 확인 대상)", "!"))
    try:
        ledger = calc.shadow_ledger(t, qs)
        evs.append(ev("compute", "독자 장부(Python)", f"기간 영향: 순 관리보수 청구 차이 누계 {D(ledger['net_fee_overbilled_total']):+,.2f}, "
                      f"종료 시점 상계 이월 부족분 {D(ledger['carryforward_shortfall_end']):+,.2f}(미실현) — 발생액과 잔액을 따로 집계"))
    except Exception as e:
        ledger = None
        coverage.append({"item": "기간 장부", "key": "전체", "status": "error", "detail": f"{type(e).__name__}: {e}"})
        evs.append(ev("compute", "독자 장부(Python)", f"기간 장부 계산 실패({type(e).__name__}) → 기간 영향을 집계하지 못함", "✗"))
    return {"results": {"quarters": quarters, "carries": carries, "carry": carries[-1] if carries else None,
                        "history": hist, "ledger": ledger, "coverage": coverage}, "events": evs}


VERIFIED = ("match", "mismatch")


def coverage_gaps(s: S) -> list[str]:
    """검사해야 할 항목 중 검사 결과가 없거나 실패한 항목. 비어 있어야 '완료'다.
    v3.1: 분배는 날짜가 아니라 원문 거래 식별자(보고서 지문 + 시작 줄)로 대조한다.
      원문에서 읽은 분배 구역 수 = 해석한 거래 수 = 검사 대장의 거래 수 = 계산 결과의 거래 수이고, 각 거래가 정확히 한 번씩 나와야 한다."""
    res = s.get("results") or {}
    gaps = []
    cov = res.get("coverage", [])
    # ---- 관리보수: 분기마다 1건
    got_q = {}
    for c in cov:
        if c["item"] == "관리보수":
            got_q.setdefault(c["key"], []).append(c)
    # v3.4: 의뢰 범위가 있으면 받은 보고서가 아니라 '받아야 하는 분기'를 기준으로 본다(collect의 자료 대기를 우회한 경우의 방어선)
    want_q = (s.get("scope") or {}).get("expected_quarters") or [x["quarter"]["period"] for x in s["statements"]]
    have = {x["quarter"]["period"] for x in s["statements"]}
    gaps += [f"관리보수 {k}: 의뢰 범위의 분기인데 보고서가 없음" for k in want_q if k not in have]
    for x in s["statements"]:
        k = x["quarter"]["period"]
        cs = got_q.get(k, [])
        if len(cs) != 1 or cs[0]["status"] not in VERIFIED:
            gaps.append(f"관리보수 {k}: " + ("검사 기록 없음" if not cs else f"검사 기록 {len(cs)}건" if len(cs) > 1 else cs[0].get("detail") or cs[0]["status"]))
    # ---- 성과보수: 원문 분배 구역마다 1건
    for x in s["statements"]:
        lc = x.get("line_check") or {}
        if lc and lc.get("distribution_sections") != len(x["distributions"]):
            gaps.append(f"{x['quarter']['period']} 보고서: 원문 분배 구역 {lc.get('distribution_sections')}개 중 {len(x['distributions'])}개만 해석됨")
    want = [d.get("id") or d["date"] for x in s["statements"] for d in x["distributions"]]
    label = {d.get("id") or d["date"]: f"{d['date']} (원문 {d.get('id') or '-'})" for x in s["statements"] for d in x["distributions"]}
    dup = sorted({w for w in want if want.count(w) > 1})
    gaps += [f"분배 식별자 중복: {w}" for w in dup]
    cov_c = [c.get("id") or c["key"] for c in cov if c["item"] == "성과보수"]
    res_c = [c.get("dist_id") or c["date"] for c in res.get("carries", [])]
    for w in want:
        cs = [c for c in cov if c["item"] == "성과보수" and (c.get("id") or c["key"]) == w]
        if len(cs) != 1 or cs[0]["status"] not in VERIFIED:
            gaps.append(f"성과보수 {label[w]}: " + ("검사 기록 없음" if not cs else f"검사 기록 {len(cs)}건" if len(cs) > 1 else cs[0].get("detail") or cs[0]["status"]))
        elif res_c.count(w) != 1:
            gaps.append(f"성과보수 {label[w]}: 계산 결과 {res_c.count(w)}건(정확히 1건이어야 함)")
    gaps += [f"성과보수 {w}: 원문에 없는 거래가 검사 대장에 있음" for w in sorted(set(cov_c) - set(want))]
    gaps += [f"성과보수 {w}: 원문에 없는 거래가 계산 결과에 있음" for w in sorted(set(res_c) - set(want))]
    gaps += [f"{c['item']} {c['key']}: {c.get('detail') or c['status']}" for c in cov
             if c["item"] in ("기간 장부", "과거 분배 이력") and c["status"] not in VERIFIED]
    return gaps


def report_gaps(s: S, rep: dict) -> list[str]:
    """보고서에 표시된 거래가 계산된 거래와 1:1인지(빠지거나 두 번 쓰인 거래가 없는지) 확인한다."""
    res = s.get("results") or {}
    calc_ids = [c.get("dist_id") or c["date"] for c in res.get("carries", [])]
    shown = [c.get("id") or c["date"] for c in rep["summary"].get("carries", [])]
    gaps = []
    if sorted(calc_ids) != sorted(shown):
        gaps.append(f"보고서 표시 거래 {len(shown)}건이 계산 거래 {len(calc_ids)}건과 1:1로 맞지 않음")
    if rep["summary"].get("n_unverified"):
        gaps.append(f"검사하지 못한 항목 {rep['summary']['n_unverified']}건")
    if rep["summary"].get("n_quarters_checked") != len(s["statements"]):
        gaps.append(f"보고서 표시 분기 {rep['summary'].get('n_quarters_checked')}개 ≠ 보고서 분기 {len(s['statements'])}개")
    eq = (s.get("scope") or {}).get("expected_quarters")
    if eq and rep["summary"].get("n_quarters_checked") != len(eq):           # v3.4: 의뢰 범위의 분기 수와도 같아야 함
        gaps.append(f"보고서 표시 분기 {rep['summary'].get('n_quarters_checked')}개 ≠ 의뢰 범위 분기 {len(eq)}개")
    return gaps


def report_node(s: S):
    gaps = coverage_gaps(s)
    if gaps:
        # 검사하지 못한 항목이 있으면 질의서(특히 '차이 없음' 문구)를 만들지 않고, 승인 기록도 저장하지 않는다
        return {"status": "needs_human", "stop_reason": "검사하지 못한 항목: " + "; ".join(gaps),
                "events": [ev("report", "T7 보고서", f"검사하지 못한 항목 {len(gaps)}개 → 완료로 처리하지 않음(질의서 미작성, 승인 기록 미저장): "
                              + "; ".join(gaps), "✗")]}
    ap = s["approval"]
    upd = {}
    if not ap.get("version"):
        # 승인 기록 저장은 발행 절차(publish.py)의 마지막 단계에서 한다. 보고서에는 저장될 버전을 미리 적고,
        # 실제 저장 버전이 다르면 발행 실패로 처리한다(평가자 보완 ⑦: 보고서·결과 저장·승인 저장이 모두 성공해야 완료).
        # v3.4 항목 4: 번호는 이력 길이가 아니라 '발급한 적 있는 가장 큰 번호 + 1'(되돌린 번호 재사용 금지). 고유 ID도 여기서 정해
        # 보고서·발행 진행 표시·저장 기록이 같은 ID를 쓴다(확정 번호는 발행 때 잠금 안에서 다시 계산).
        n = ApprovalMemory(s["memory_dir"], scripted=s["mode"] == "scripted").next_version(s["fund_id"])
        upd = {"approval": {**ap, "pending_version": n, "pending_id": ap.get("pending_id") or uuid.uuid4().hex},
               "terms_source": s["terms_source"].replace("(저장 대기)", f" v{n}")}
    try:
        rep = report.build({**s, **upd})
        rg = report_gaps(s, rep)
    except Exception as e:                      # 보고서 작성 실패: 실패를 명시하고 발행·승인 저장을 하지 않는다(재평가 report_failure)
        return {"status": "failed", "stop_reason": f"보고서 작성 실패: {type(e).__name__}: {e} (질의서 미작성, 승인 기록 미저장)",
                "events": [ev("report", "T7 보고서", f"보고서 작성 실패({type(e).__name__}) → 완료로 처리하지 않음, 승인 기록 저장 안 함", "✗")]}
    if rg:
        return {"status": "needs_human", "stop_reason": "보고서 대조 실패: " + "; ".join(rg),
                "events": [ev("report", "T7 보고서", "보고서 표시 내용이 계산 결과와 1:1로 맞지 않음 → 완료로 처리하지 않음: " + "; ".join(rg), "✗")]}
    n = rep["summary"]["n_issues"]
    return {**upd, "report": rep, "status": "report_ready", "stop_reason": "질의서 작성 완료",
            "events": [ev("report", "T7 보고서", f"내부 검토 메모 + 운용사 질의서 초안 작성 (확인 필요 {n}건) → 발행 절차(저장 확인 → 승인 기록 → 최신본 공개)로", "✓")]}


def build_graph(checkpointer):
    g = StateGraph(S)
    for name, fn in [("plan", plan), ("collect", collect), ("extract", extract), ("verify", verify),
                     ("resolve", resolve_node), ("approve", approve), ("compute", compute), ("report", report_node)]:
        g.add_node(name, fn)
    g.set_entry_point("plan")
    g.add_conditional_edges("plan", lambda s: END if s.get("status") == "stopped_input" else "collect")
    g.add_conditional_edges("collect", lambda s: END if s.get("status") in ("stopped_input", "awaiting_documents") else "extract")
    g.add_edge("extract", "verify")
    g.add_conditional_edges("verify", after_verify)
    g.add_edge("resolve", "approve")
    g.add_conditional_edges("approve", after_approve)
    g.add_edge("compute", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)


def new_run(fund_id, fund_dir, memory_dir, mode="interactive", extractor=None, supersedes=None, revision=1, investor=None,
            review_period=None, amendments_check=None, scope=None, why=None):
    run_id = f"{fund_id}-{uuid.uuid4().hex[:8]}"
    if extractor is not None:
        RUNTIME[run_id] = {"extractor": extractor}
    inv = (investor or investor_key()).strip().lower()
    init = {"fund_id": fund_id, "fund_dir": str(fund_dir), "run_id": run_id, "mode": mode, "revision": revision,
            # 검증 대상 투자자는 실행을 시작할 때 한 번 정해 상태에 고정한다. 새 차수로 다시 시작할 때는 이전 실행의 값을 물려받는다(v3.2)
            "investor": inv,
            # v3.4: 의뢰 범위도 시작할 때 한 번 고정한다. 새 차수·재검사는 이전 실행의 범위를 그대로 물려받는다
            "scope": scope or make_scope(fund_id, inv, review_period, amendments_check),
            "memory_dir": str(memory_dir), "extractor": getattr(extractor, "name", "offline"), "events": []}
    if supersedes:
        init["supersedes"] = supersedes
        init["events"] = [ev("plan", "Orchestrator", f"차수 {revision}: 이전 실행 {supersedes}" +
                             (why or "이 승인 대기 중 입력 변경으로 무효화됨") + " → 처음부터 다시 수집·판단", "!")]
    return run_id, init
