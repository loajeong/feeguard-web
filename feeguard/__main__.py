"""FeeGuard 명령줄 도구.

  python -m feeguard generate [--seed 7]                 합성 문서·정답 생성 (data/)
  python -m feeguard run F02                             실행 → 사람 승인 단계에서 멈추고 승인 요청서 저장
  python -m feeguard approve F02 --approver 홍길동 [--edit 필드=값:사유 [--confirm-override]] [--resolve 이슈ID=메모]
                             [--mfn 이슈ID=yes|no --mfn-file 근거파일 (--mfn-page 쪽 | --mfn-section 조항) --mfn-quote "원문 인용"]
                             [--reject 사유 | --hold 메모] [--run-id 실행ID]
                             (같은 펀드에 승인 대기가 여럿이면 목록을 보여 주고 --run-id 지정을 요구)
  python -m feeguard run F02 --interactive               터미널에서 바로 승인
  python -m feeguard run F02 --scripted                  평가 모드(판단 보류가 없을 때만 스크립트가 승인)
  python -m feeguard run-dir <폴더>                      임의의 새 펀드 폴더(documents/, statements/) 실행
  python -m feeguard run F02 --review-from 2026-01-01 --review-to 2026-12-31   검토 의뢰 범위 지정(v3.4, 분기 경계)
  python -m feeguard recheck F12                         자료 대기 중인 업무를 같은 의뢰 범위로 다시 검사(v3.4)
  python -m feeguard evaluate [--seeds 10]               정답 테스트
  python -m feeguard check-claude F01                    ANTHROPIC_API_KEY로 실제 Claude 추출 점검
  python -m feeguard attack                              검증 장치 공격 시험 통계(output/attack.json)
  python -m feeguard export-web                          웹 데모용 실행 기록 생성(같은 코드로 만든 평가·공격 결과만 연결)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import runner
from .terms import FIELD_KO

ROOT = Path(__file__).resolve().parents[1]
DATA, OUT = ROOT / "data", ROOT / "output"


def _print_events(st, since=0):
    for e in st.get("events", [])[since:]:
        print(f"{e['t']} {e['level']} {e['stage']:<9} [{e['tool']}] {e['msg']}")


def _show_request(fund, req):
    print("\n" + "=" * 78 + f"\n[사람 승인 요청] {fund} — 조건표 (문서 지문 {req['docset_hash'][:12]}…)")
    _show_scope(req.get("review_scope"))
    from .terms import Terms
    t = Terms(req["timeline"])
    for f, ko in FIELD_KO.items():
        es = req["timeline"].get(f)
        if not es:
            print(f"  {ko:<22} ✗ 값 없음 (사람 입력 필요)")
            continue
        for e in es:
            when = f" ({e['from']}부터)" if e.get("from") else ""
            print(f"  {ko:<22} {e['value']}{when}  ← {e['doc']} {e['section']} [{e['kind']}]  \"{e['quote'][:70]}…\"")
    for e in req.get("excluded_documents", []):
        print(f"  ⊘ 적용하지 않음: {e['doc']} — {e['reason']}")
    for i in req["issues"]:
        cc = i.get("crosscheck")
        if cc:                                   # D: 규칙·Claude 대조 보류는 두 결과·원문·제안값을 줄로 나눠 보여 준다
            _show_crosscheck(i, cc)
            continue
        print(f"  {'✗ 판단 보류' if i['level'] == 'blocker' else '! 경고'}: {i['message']}  (issue_id={i['id']})")
    for e in req.get("errors", []):
        print(f"  ! 이전 입력 오류: {e}")
    pa = req.get("previous_approval")
    if pa:
        print(f"  ↺ 이전 승인 v{pa['version']}(규칙 {pa.get('rules_version')}): {pa['why']} → 그대로 쓰지 않고 새로 승인 받음")
    for e in req.get("previous_edits", []):
        print(f"  ↺ 이전 승인 v{e['approved_version']}({e['approver']})의 사람 수정: {FIELD_KO.get(e['field'], e['field'])} {e.get('old')} → {e['new']} "
              f"(사유: {e['reason']}) — 문서나 판독값이 달라져 자동 적용하지 않음. 계속 맞으면 다시 입력하세요.")
    print("=" * 78)


def _show_crosscheck(i, cc):
    from .crosscheck import STATUS_KO
    from .terms import show_value
    print(f"  ✗ 판단 보류: {i['doc']} 규칙 판독과 Claude 판독 대조 — {STATUS_KO.get(cc['status'], cc['status'])}  (issue_id={i['id']})")
    if cc["status"] == "error":
        print(f"      사유: {cc.get('error')}")
        print("    → 대조할 수 없어 계산 보류: 다시 실행하거나 규칙 판독(offline)으로 실행(메모·값 입력으로는 진행 불가)")
        return
    for d in cc.get("diffs", []):
        print(f"      [{d['label']}]")
        print(f"        규칙  : {d['rule']}")
        print(f"        Claude: {d['claude']}")
        if d.get("quote"):
            print(f"        원문  : \"{d['quote'][:150]}\"" + (f" ({d['section']})" if d.get("section") else ""))
    for r in cc.get("rejected", []):
        print(f"      ⊘ 받지 않음(원문 대조 실패): {r['item']} {r.get('value')} — {r['reason']}")
    for p in cc.get("proposals", []):
        when = f" ({p['from']}부터)" if p.get("from") else ""
        print(f"      ▷ 제안값(확정 아님, 자동 입력 안 함): {FIELD_KO.get(p['field'], p['field'])} {show_value(p['field'], p['value'])}{when}"
              f" — Claude 판독, 원문 대조 통과 — 원문 \"{p['quote'][:150]}\" ({i['doc']} {p['section']}, {p['page']}쪽)")
    flds = ", ".join(FIELD_KO.get(f, f) for f in (i.get("fields") or []))
    print(f"    → 원문을 확인하고 {flds}을(를) 근거와 함께 직접 입력하세요(--edit 필드=값, 사유 필수). 메모만으로는 진행 불가")


def _show_scope(sv):
    """v3.4: 검토 범위(또는 미지정 경고)와 담당자 확인 사항."""
    if not sv:
        return
    print(("  ⚠ " if not sv.get("specified") else "  검토 범위: ") + sv["label"])
    ac = sv.get("amendment_check")
    if ac:
        print(f"  ☐ 담당자 확인 사항(변경계약 확인 상태: {ac['status']}): {ac['note'].removeprefix('담당자 확인 사항: ')}")


def _decision_from_args(a):
    if a.reject:
        return {"decision": "reject", "approver": a.approver, "comment": a.reject}
    if a.hold is not None:
        return {"decision": "hold", "approver": a.approver, "comment": a.hold, "questions": a.question or []}
    edits = []
    for s in a.edit or []:
        k, rest = s.split("=", 1)
        v, _, reason = rest.partition(":")
        edits.append({"field": k, "value": v, "reason": reason, "confirmed": a.confirm_override})
    res = []
    for s in a.resolve or []:
        k, _, note = s.partition("=")
        res.append({"issue_id": k, "note": note})
    for s in a.mfn or []:                                   # MFN: 행사 여부 + 근거 파일·위치·원문 인용(v3.1)
        k, _, rest = s.partition("=")
        ex, _, text = rest.partition(":")                   # 예전 형식(이슈ID=no:문장)의 문장은 근거로 받지 않는다(엔진이 거부·안내)
        evid = ({"file": a.mfn_file, "page": a.mfn_page, "section": a.mfn_section, "quote": a.mfn_quote}
                if a.mfn_file else text.strip())
        res.append({"issue_id": k, "mfn_exercised": ex.strip().lower(), "evidence": evid})
    return {"decision": "approve", "approver": a.approver, "edits": edits, "resolutions": res, "comment": a.comment or ""}


# 한글 자판 상태에서 a/r/h를 누르면 ㅁ/ㄱ/ㅗ가 입력된다 → 같은 키로 인정하되, 어떻게 알아들었는지 화면에 밝힌다.
_CHOICE = {"a": "a", "ㅁ": "a", "승인": "a", "r": "r", "ㄱ": "r", "반려": "r", "h": "h", "ㅗ": "h", "보류": "h"}
_NONE = ("", "없음", "none", "no", "n", "-")


def _ask_choice():
    while True:
        raw = input("승인(a) / 보류(h: 운용사 자료 요청 후 재검토) / 반려(r)? ").strip().lower()
        c = _CHOICE.get(raw)
        if c:
            if raw not in ("a", "r", "h"):
                print(f"  ↳ '{raw}' → {dict(a='승인', r='반려', h='보류')[c]}(으)로 인식했습니다.")
            return c
        print("  ↳ a, h, r 중 하나만 입력하세요. (승인처럼 되돌리기 어려운 결정은 추측해서 처리하지 않습니다)")


def _current(req, k):
    from .terms import Terms
    try:
        return Terms(req["timeline"]).entry_at(k)
    except KeyError:
        return None


def _hint(k):
    from .agent import ALLOWED
    return f"가능한 값: {', '.join(sorted(map(str, ALLOWED[k])))}" if k in ALLOWED else "형식: 화면의 다른 값과 같은 표기(비율은 0.02처럼)"


def _ask_edit(req, k, v, r):
    """수정 1건을 바로 검사한다. 통과하면 edit dict, 아니면 None(사유를 화면에 안내)."""
    from .terms import typed, FIELD_TYPES
    from .agent import ALLOWED
    try:
        tv = typed(k, v)
        if k in ALLOWED and tv not in ALLOWED[k]:
            raise ValueError
    except Exception:
        print(f"  ↳ {FIELD_KO[k]} 값 '{v}'을(를) 읽을 수 없습니다. {_hint(k)}"); return None
    while not r:
        r = input(f"  {FIELD_KO[k]} 수정 근거(문서·조항 또는 확인 경로): ").strip()
    ed = {"field": k, "value": v, "reason": r}
    src = _current(req, k)
    if src and src["kind"] != "human" and typed(k, src["value"]) != tv:
        print(f"  ※ 원문 근거: {src['doc']} {src['section']} \"{src['quote'][:90]}…\" → 값 {src['value']}")
        if input(f"  원문 값 {src['value']}을(를) {v}(으)로 덮어씁니다. 의도한 변경입니까? (y/n) ").strip().lower() not in ("y", "ㅛ", "yes", "예"):
            print("  ↳ 이 수정은 반영하지 않았습니다."); return None
        ed["confirmed"] = True
    return ed


def _interactive(fund, req):
    _show_request(fund, req)
    approver = ""
    while not approver:
        approver = input("승인자 이름: ").strip()
    c = _ask_choice()
    if c == "r":
        return {"decision": "reject", "approver": approver, "comment": input("반려 사유: ")}
    if c == "h":
        q = input("운용사에 추가로 물을 내용(없으면 Enter): ").strip()
        return {"decision": "hold", "approver": approver, "comment": input("메모(없으면 Enter): ").strip(), "questions": [q] if q else []}
    edits, res = [], []
    # 값이 빈 항목은 먼저 하나씩 묻는다: 실무자가 필드 이름을 몰라도 채울 수 있게
    for k in [k for k in FIELD_KO if not req["timeline"].get(k)]:
        print(f"\n[값 없음] {FIELD_KO[k]} ({k}) — 계약서에서 근거를 찾았다면 값을 입력하세요. {_hint(k)}")
        while True:
            v = input("  값(근거를 모르면 Enter → 보류로 전환): ").strip()
            if v.lower() in _NONE:
                print("  ↳ 값이 없으면 계산할 수 없어 보류로 전환합니다. 운용사 자료 요청서를 만듭니다.")
                return {"decision": "hold", "approver": approver, "comment": f"{FIELD_KO[k]} 근거 미확인", "questions": []}
            ed = _ask_edit(req, k, v, "")
            if ed:
                edits.append(ed); break
    print("\n다른 조건을 고칠 게 없으면 Enter를 누르세요.")
    print("수정 형식: 필드키=값:근거 (예: day_count=360:부속합의서 §2) / 필드키: " + ", ".join(FIELD_KO))
    while True:
        s = input("수정할 조건(필드키=값:근거, 빈 줄이면 끝): ").strip()
        if s.lower() in _NONE:
            break
        k, sep, rest = s.partition("=")
        k = k.strip()
        if not sep or k not in FIELD_KO or not rest.strip():
            print("  ↳ 형식이 맞지 않아 무시했습니다. '필드키=값:근거' 형식으로 다시 입력하거나 Enter로 끝내세요.")
            continue
        v, _, r = rest.partition(":")
        ed = _ask_edit(req, k, v.strip(), r.strip())
        if ed:
            edits.append(ed)
    filled = {e["field"] for e in edits}
    for i in req["issues"]:
        if i["level"] != "blocker":
            continue
        if i["concept"] == "missing_field" and any(f"'{FIELD_KO[f]}'" in i["message"] for f in filled):
            continue                                   # 값을 채웠으면 그 자체가 해소
        if i.get("fields") and set(i["fields"]) & filled:
            continue                                   # 해당 요율을 직접 입력했으면 해소
        if i.get("resolvable") is False:
            print(f"  ↳ [{i['message'][:80]}…]\n    이 항목은 메모로 해소할 수 없습니다(자료가 맞지 않거나 이 도구가 처리하지 않는 항목)"
                  + (f" — 값 항목이므로 위 '수정할 조건'에서 {', '.join(i['fields'])} 값을 근거와 함께 입력하면 진행할 수 있습니다." if i.get("fields") else "")
                  + " → 보류로 전환해 운용사 자료 요청서를 만듭니다.")
            return {"decision": "hold", "approver": approver, "comment": "자료 불일치로 계산 보류", "questions": []}
        if i["concept"] == "mfn":
            print(f"\n[MFN 판단] {i['message']}")
            ex = input("  투자자가 MFN 선택권을 행사했습니까? (y=행사함 / n=행사 안 함 / Enter=모름 → 보류): ").strip().lower()
            if ex not in ("y", "ㅛ", "n", "ㅜ"):
                return {"decision": "hold", "approver": approver, "comment": "MFN 행사 여부 미확인", "questions": ["MFN 선택권 행사 여부와 적용 요율"]}
            ex = "yes" if ex in ("y", "ㅛ") else "no"
            f = input("  근거 파일 경로(예: evidence/MFN_확인서.pdf, 펀드 폴더 기준 또는 전체 경로): ").strip()
            if not f:
                return {"decision": "hold", "approver": approver, "comment": "MFN 근거 자료 없음", "questions": ["MFN 선택권 행사 여부 확인 자료"]}
            pg = input("  근거가 있는 쪽 번호(모르면 Enter 후 조항 입력): ").strip()
            sec = "" if pg else input("  근거가 있는 조항 번호: ").strip()
            quote = input("  근거 문장(파일에 있는 그대로 복사): ").strip()
            evid = {"file": f, "page": int(pg) if pg.isdigit() else (pg or None), "section": sec or None, "quote": quote}
            if ex == "yes" and not ({"mgmt_rate_ip", "mgmt_rate_post"} & filled):
                print("  ↳ MFN을 행사했다면 바뀐 관리보수율을 위의 '수정할 조건'에서 근거와 함께 입력해야 계산할 수 있습니다 → 보류로 전환합니다.")
                return {"decision": "hold", "approver": approver, "comment": "MFN 행사 후 요율 미입력", "questions": ["MFN 행사로 적용되는 관리보수율과 근거"]}
            res.append({"issue_id": i["id"], "mfn_exercised": ex, "evidence": evid})
            continue
        note = input(f"판단 보류 해소 근거 [{i['message'][:60]}…] (모르면 Enter → 보류로 전환): ").strip()
        if note.lower() in _NONE:
            return {"decision": "hold", "approver": approver, "comment": "판단 보류 미해소", "questions": []}
        res.append({"issue_id": i["id"], "note": note})
    return {"decision": "approve", "approver": approver, "edits": edits, "resolutions": res}


def _finish(fund, st, pend):
    """결과 파일은 발행 절차(publish.py)가 실행 폴더에 이미 저장했다. 여기서는 위치와 상태만 보여 준다(v3.1).
    최신 상태는 output/<펀드>/<투자자>/latest.json. 이전 실행의 질의서는 그 실행 폴더에만 남고 최신본이 아니다."""
    pub = st.get("published") or {}
    d = Path(pub["dir"]) if pub.get("dir") else None
    if st.get("decision_notice"):                     # v3.4 항목 4: 이번 결정이 적용되지 않았으면 결과보다 먼저 알린다
        print(f"\n⚠ {st['decision_notice']}")
    if pend:
        _show_request(fund, pend)
        print(f"\n⏸ 사람 승인 대기 — 요청서: {d / 'approval_request.json' if d else '(저장 실패)'}"
              + (f"\n   ※ 발행 기록 저장 실패: {st['publish_error']}" if st.get("publish_error") else "")
              + f"\n   승인: python -m feeguard approve {fund} --approver <이름> [--edit 필드=값:사유] [--resolve 이슈ID=메모] / 보류: --hold <메모>")
        return
    label = {"awaiting_documents": "자료 대기"}.get(st.get("status"))
    if st.get("status") == "done":                    # v3.4 항목 4: done = 결과 초안(조건만 승인됨), 결과 발행 승인은 별도
        ap = st.get("approval") or {}
        how = "재사용" if (ap.get("reused_from_id") or ap.get("reused_from_version")) else "신규"
        label = f"결과 초안 · 조건만 승인됨[조건 승인 v{ap.get('version')} {how}], 결과 발행 승인 전"
    print(f"\n상태: {st.get('status')}{f'({label})' if label else ''} — {st.get('stop_reason', '')}")
    sm = (st.get("report") or {}).get("summary") or {}
    if st.get("status") == "done" and sm.get("judgment_basis"):     # v3.4 항목 5: 판단 출처별 건수 한 줄(자세한 표는 review.md)
        print("판단 출처: " + " · ".join(f"{k} {v}건" for k, v in sm["judgment_basis"].items())
              + f" (질의서에 밝힌 사람 판단 {sm.get('n_reviewer_judgments', 0)}건, 자세한 내용은 review.md '판단 출처')")
    if st.get("status") == "done" and st.get("run_id"):
        print(f"결과 발행 승인(내부 확정, 외부 발송 승인 아님): python -m feeguard approve-result {fund} --run-id {st['run_id']} --approver <이름>\n"
              f"   ※ 허용 목록 {OUT / 'result_approvers.json'} 에 이름이 있어야 함 · 이름 입력은 본인 인증이 아님")
    if st.get("scope") and st.get("status") in ("done", "awaiting_documents"):
        from .report import scope_view
        _show_scope(scope_view(st))
    if not d:
        return
    if (d / "data_request.md").exists():
        print(f"운용사 자료 요청서: {d / 'data_request.md'}")
    if st.get("status") == "done":
        print(f"내부 검토 메모: {d / 'review.md'}\n운용사 질의서 초안(외부용, 발송 전 별도 승인 필요): {d / 'letter_draft.md'}")
    print(f"실행 기록: {d / 'run.json'}\n최신 상태: {pub.get('latest')}")


def _pending_runs(fund):
    """이 펀드의 투자자별 최신 상태(output/<펀드>/<투자자>/latest.json) 가운데 승인 대기인 실행 목록(v3.2.1).
    승인은 투자자별 '최신 실행'에만 할 수 있으므로(runner.check_latest), 승인 가능한 요청은 이 목록이 전부다.
    읽을 수 없는 최신 상태 파일은 따로 돌려준다(그 안에 대기 건이 있는지 알 수 없음)."""
    found, broken = [], []
    # v3.3: 최신 상태 파일이 아예 없는 투자자 폴더도 '알 수 없음'으로 센다(재검증 정정서 4절: 한쪽 파일이 없으면 목록에서 빠져
    #       남은 1건이 자동 승인되던 문제). 실행 기록(runs)이 있는데 latest.json이 없으면 그 투자자의 대기 여부를 알 수 없다.
    for d in sorted(x for x in (OUT / fund).glob("*") if x.is_dir()):
        if (d / "runs").is_dir() and not (d / "latest.json").exists():
            broken.append(d / "latest.json")
    for p in sorted((OUT / fund).glob("*/latest.json")):
        try:
            lt = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            broken.append(p)
            continue
        if not isinstance(lt, dict) or not lt.get("run_id"):
            broken.append(p)
            continue
        if lt.get("status") != "awaiting_approval":
            continue
        investor = p.parent.name
        try:
            investor = json.loads((Path(lt["dir"]) / "STATUS.json").read_text(encoding="utf-8")).get("investor") or investor
        except Exception:
            pass
        found.append({"run_id": lt["run_id"], "investor": investor, "revision": lt.get("revision", 1),
                      "request": str(Path(lt["dir"]) / "approval_request.json") if lt.get("dir") else ""})
    return found, broken


def _choose_run(a):
    """approve 대상 실행 ID를 정한다(v3.2.1). v3.2까지는 펀드별로 마지막에 시작한 실행 하나만 기억해(threads.json) 그것을 승인했다.
    그래서 같은 펀드에 서로 다른 투자자의 대기가 둘이면 묻지 않고 나중 것을 승인했고, 앞의 대기는 명령줄로 승인할 수 없었다."""
    from .publish import recover
    for m in recover(OUT, a.fund):                  # v3.3: 중간에 끊긴 발행을 먼저 정리하고 목록을 만든다
        print("발행 정리:", m)
    pending, broken = _pending_runs(a.fund)
    ids = [x["run_id"] for x in pending]
    listing = "\n".join(f"  - {x['run_id']}  투자자 {x['investor']} · 차수 {x['revision']} · 요청서 {x['request']}" for x in pending)
    warn = "".join(f"\n  ※ {'없는' if not p.exists() else '읽을 수 없는'} 최신 상태 파일: {p}" for p in broken)
    if a.run_id:
        if a.run_id not in ids:
            sys.exit(f"{a.fund}: 실행 {a.run_id}은(는) 승인 대기 중인 최신 실행이 아닙니다. 승인 대기 목록:\n{listing or '  (없음)'}{warn}")
        return a.run_id, pending[ids.index(a.run_id)]
    if len(pending) > 1 or (pending and broken):
        sys.exit(f"{a.fund}: 승인 대기 중인 실행이 {len(pending)}건입니다" + (" (없거나 읽을 수 없는 최신 상태 파일도 있음 — 그 투자자의 대기 여부를 알 수 없음)" if broken else "")
                 + f" — 어느 요청을 승인할지 --run-id 로 지정하세요.\n{listing}{warn}\n"
                 + f"  예: python -m feeguard approve {a.fund} --approver <이름> --run-id {ids[0]}")
    if pending:
        return ids[0], pending[0]
    rid = runner.last_thread(a.fund)            # 대기 건이 없음 → 기존과 같이 마지막 실행으로 재개를 시도(거부 사유가 출력됨)
    if not rid:
        sys.exit(f"{a.fund}: 승인 대기 중인 실행이 없습니다. 먼저 run을 실행하세요.")
    return rid, None


def _extractor(a):
    if getattr(a, "extractor", "offline") == "claude":
        from .extract import ClaudeExtractor
        return ClaudeExtractor(model=a.model)
    if getattr(a, "demo_hallucination", False):
        from .extract import HallucinationInjector
        return HallucinationInjector()
    return None


def _utf8_console():
    """Windows 기본 콘솔(cp949 등)에서 ✓·→ 같은 기호를 출력하다 멈추지 않게 표준 출력을 UTF-8로 맞춘다(v3.2)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv=None):
    _utf8_console()
    ap = argparse.ArgumentParser(prog="feeguard")
    sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("generate"); g.add_argument("--seed", type=int, default=7)
    for name in ("run", "run-dir"):
        r = sp.add_parser(name)
        r.add_argument("target")
        r.add_argument("--interactive", action="store_true")
        r.add_argument("--scripted", action="store_true")
        r.add_argument("--fresh", action="store_true", help="이 펀드의 장기 메모리 삭제 후 실행")
        r.add_argument("--extractor", choices=["offline", "claude"], default="offline")
        r.add_argument("--model", default="claude-sonnet-5-5")
        r.add_argument("--demo-hallucination", action="store_true")
        r.add_argument("--investor", help="검증 대상 투자자 이름(보고서 Investor·사이드레터 수신인과 대조). 기본: Korea Investment Corporation")
        r.add_argument("--review-from", help="검토 의뢰 기간 시작일 YYYY-MM-DD(분기 시작일). --review-to와 함께 지정")
        r.add_argument("--review-to", help="검토 의뢰 기간 종료일 YYYY-MM-DD(분기 말일). 생략하면 '의뢰 범위 미지정'(받은 분기만 검사)")
        r.add_argument("--amendments-confirmed", help="담당자 확인 내용: '확인자: 기간 중 미입력 변경계약·사이드레터 없음 확인' 등")
    k = sp.add_parser("recheck", help="자료 대기 중인 업무를 같은 의뢰 범위로 다시 검사")
    k.add_argument("fund"); k.add_argument("--investor")
    p = sp.add_parser("approve")
    p.add_argument("fund"); p.add_argument("--approver", required=True)
    p.add_argument("--edit", action="append"); p.add_argument("--resolve", action="append")
    p.add_argument("--mfn", action="append", help="MFN 판단: 이슈ID=yes|no (근거는 아래 --mfn-* 로 지정)")
    p.add_argument("--mfn-file", help="MFN 행사 여부 근거 파일(펀드 폴더 기준 또는 전체 경로)")
    p.add_argument("--mfn-page", type=int, help="근거가 있는 쪽")
    p.add_argument("--mfn-section", help="근거가 있는 조항(쪽 대신)")
    p.add_argument("--mfn-quote", help="근거 문장(파일 원문 그대로)")
    p.add_argument("--reject"); p.add_argument("--comment")
    p.add_argument("--hold", help="보류 메모: 계산하지 않고 운용사 자료 요청서 작성")
    p.add_argument("--question", action="append", help="보류 시 운용사에 추가로 물을 내용")
    p.add_argument("--confirm-override", action="store_true", help="--edit가 원문 값을 덮어쓰는 것을 확인함")
    p.add_argument("--run-id", help="승인할 실행 ID(같은 펀드에 승인 대기가 여럿일 때 필수)")
    q = sp.add_parser("approve-result", help="결과 초안의 결과 발행 승인(내부 확정 · 외부 발송 승인 아님)")
    q.add_argument("fund"); q.add_argument("--run-id", required=True, help="승인할 실행 ID(필수)")
    q.add_argument("--approver", required=True); q.add_argument("--comment", default=""); q.add_argument("--investor")
    x = sp.add_parser("cancel-result", help="결과 발행 승인 취소(기록은 남김)")
    x.add_argument("fund"); x.add_argument("--approval-id", required=True); x.add_argument("--by", required=True)
    x.add_argument("--reason", required=True)
    h = sp.add_parser("results", help="결과 발행 승인 기록 조회")
    h.add_argument("fund"); h.add_argument("--investor")
    e = sp.add_parser("evaluate"); e.add_argument("--seeds", type=int, default=1)
    c = sp.add_parser("check-claude"); c.add_argument("fund"); c.add_argument("--model", default="claude-sonnet-5-5")
    sp.add_parser("attack")
    sp.add_parser("export-web")
    a = ap.parse_args(argv)

    if a.cmd == "generate":
        from .synth import generate
        m = generate(DATA, a.seed)
        print(f"펀드 {len(m['funds'])}개 생성 → {DATA}")
    elif a.cmd in ("run", "run-dir"):
        fund_dir = DATA / "funds" / a.target if a.cmd == "run" else Path(a.target)
        fund = a.target if a.cmd == "run" else fund_dir.name
        if a.fresh:
            from .memory import ApprovalMemory
            ApprovalMemory(OUT / "memory").clear(fund)
            ApprovalMemory(OUT / "memory", scripted=True).clear(fund)
        if a.investor:
            os.environ["FEEGUARD_INVESTOR"] = a.investor
        mode = "scripted" if a.scripted else "interactive"
        period = (a.review_from, a.review_to) if (a.review_from or a.review_to) else None
        rid, st, pend = runner.start(fund, fund_dir, mode=mode, extractor=_extractor(a), review_period=period,
                                     amendments_check=a.amendments_confirmed)
        _print_events(st)
        while pend and a.interactive:
            n = len(st["events"])
            st, pend = runner.resume(rid, _interactive(fund, pend))
            if st.get("run_id") and st["run_id"] != rid:
                # v3.2: 승인 대기 중 입력이 바뀌면 새 차수 실행이 시작된다 → 다음 승인은 그 새 실행에 보낸다
                # (v3.1은 처음 실행 ID에 계속 보내 같은 터미널에서 재승인이 되지 않았다 — 재검증 결함 5)
                print(f"\n↻ 승인 대기 중 입력이 바뀌어 새 차수 실행 {st['run_id']}(차수 {st.get('revision')})으로 다시 시작했습니다. 새 승인 요청입니다.")
                rid = st["run_id"]
                n = 0
            _print_events(st, n)
        _finish(fund, st, pend)
    elif a.cmd == "approve":
        rid, target = _choose_run(a)
        if target:
            print(f"승인 대상: 실행 {rid} · 투자자 {target['investor']} · 차수 {target['revision']}")
        st, pend = runner.resume(rid, _decision_from_args(a))
        _print_events(st, max(0, len(st["events"]) - 20))
        _finish(a.fund, st, pend)
    elif a.cmd == "approve-result":
        from .release import describe
        from .publish import recover
        from .memory import LockTimeout
        try:
            for m in recover(OUT, a.fund):
                print("발행 정리:", m)
        except LockTimeout as e:                  # 잠금 시간 초과는 오류 화면 대신 안내(승인 단계가 다시 판단해 거부함)
            print(f"⚠ 발행 정리를 하지 못함: {e}")
        t = describe(OUT, a.fund, a.run_id, a.investor)
        if t:
            print(f"승인 대상: 실행 {t['run_id']} · 투자자 {t['investor']} · 상태 {t['status']} · 의뢰 범위 {t['period']} · "
                  f"확인 필요 {t['n_issues']}건 · {t['condition'] or '조건 승인 정보 없음'} · 스냅샷 {(t['snapshot_hash'] or '없음')[:12]}")
        r = runner.approve_result(a.fund, a.run_id, a.approver, investor=a.investor, comment=a.comment)
        if r["status"] == "refused":
            sys.exit("결과 발행 승인 거부:\n" + "\n".join(f"  - {w}" for w in r["reasons"]))
        print(("⚠ " if r["status"] != "approved" else "") + r["message"])
        print("   ※ 이름 입력은 본인 인증이 아님. 질의서(letter_draft.md)는 여전히 발송 전 초안")
    elif a.cmd == "cancel-result":
        r = runner.cancel_result(a.fund, a.approval_id, a.by, a.reason)
        if r["status"] != "cancelled":
            sys.exit("결과 발행 승인 취소 거부:\n" + "\n".join(f"  - {w}" for w in r["reasons"]))
        print(r["message"])
    elif a.cmd == "results":
        from .publish import recover
        from .release import release_of
        from .memory import LockTimeout
        try:
            for m in recover(OUT, a.fund):
                print("발행 정리:", m)
        except LockTimeout as e:                  # 잠금 시간 초과만 안내하고 기록 조회는 계속(다른 오류는 그대로)
            print(f"⚠ 발행 정리를 하지 못함: {e}")
        h = runner.result_history(a.fund, investor=a.investor)
        if not h["readable"]:
            print(f"⚠ 승인 여부 확인 불가: {h['message']}")
        for r in h["records"]:
            print(f"{r['number']} · {release_of(r)['label']} · 실행 {r['run_id']} · 투자자 {r.get('investor')} · ID {r['approval_id']}")
        if h["readable"] and not h["records"]:
            print("결과 발행 승인 기록 없음(모든 결과가 초안 상태)")
    elif a.cmd == "recheck":
        try:
            rid, st, pend = runner.recheck(a.fund, investor=a.investor)
        except RuntimeError as e:
            sys.exit(str(e))
        _print_events(st)
        _finish(a.fund, st, pend)
    elif a.cmd == "evaluate":
        from .evaluate import evaluate
        r = evaluate(seeds=tuple(range(1, a.seeds + 1)) if a.seeds > 1 else (7,))
        OUT.mkdir(exist_ok=True)
        (OUT / "evaluation.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(json.dumps(r["total"], ensure_ascii=False, indent=1))
    elif a.cmd == "check-claude":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            sys.exit("ANTHROPIC_API_KEY 환경변수가 필요합니다.")
        from .docs import read_document, HybridIndex
        from .extract import ClaudeExtractor, verify_field, Extraction
        doc = read_document(next((DATA / "funds" / a.fund / "documents").glob("01_LPA.pdf")))
        got = ClaudeExtractor(model=a.model).extract_lpa(doc, HybridIndex(doc.clauses))
        truth = {f["fund_id"]: f for f in json.loads((DATA / "ground_truth.json").read_text(encoding="utf-8"))}.get(a.fund)
        mp = {"investment_period_end": "ip_end", "mgmt_rate_ip": "rate_ip", "mgmt_rate_post": "rate_post"}
        for k, v in got.items():
            ok, why = verify_field(v, doc) if v else (False, ["값 없음"])
            tv = truth["true_terms"][mp.get(k, k)] if truth else "?"
            print(f"{FIELD_KO[k]:<22} {v.value if v else None!s:<14} 정답 {tv!s:<14} 검증 {'통과' if ok else '실패: ' + '; '.join(why)}")
    elif a.cmd == "attack":
        import importlib.util
        from . import build_info
        spec = importlib.util.spec_from_file_location("fg_attack", ROOT / "tests" / "test_verification.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        stats = mod.run()
        OUT.mkdir(exist_ok=True)
        (OUT / "attack.json").write_text(json.dumps({"meta": build_info(), "stats": stats}, ensure_ascii=False, indent=1), encoding="utf-8")
        for k in sorted(stats):
            print(f"{k}: 1·2단계 {stats[k][1]}/{stats[k][0]} 차단, 3단계 포함 {stats[k][2]}/{stats[k][0]}")
    elif a.cmd == "export-web":
        from .webexport import export, load_matching
        ev, at = load_matching(OUT / "evaluation.json", OUT / "attack.json")
        print(export(eval_data=ev, attack_data=at))


if __name__ == "__main__":
    main()
