"""T7 보고서: 내부 검토 요약 + 운용사 질의서 초안.

숫자는 전부 코드가 계산한 값을 템플릿에 넣는다(LLM이 숫자를 옮겨 적지 않음).

1차 대비 (외부 평가 4번): 'LP 부담 영향 합계' 한 숫자를 없앴다.
  ① 순 관리보수 초과 납부 누계 (기간 중 발생액, 실현)
  ② 검토 종료 시점 상계 이월 잔액 부족분 (잔액, 미실현 — 앞으로 보수에서 차감받을 권리가 줄어든 몫이며 확정 손실이 아님)
  ③ 이번 분배 성과보수 차이, ④ 과거 분배 이력 차이(별도 확인)
를 따로 보여준다. ②는 펀드 잔여 기간에 실제로 쓸 수 있는지에 따라 가치가 달라진다.
"""
from __future__ import annotations

from . import evidence as EV
from .money import D, money, usd
from .terms import FIELD_KO, show_value

EN = {
    "basis_switch_missed": "the fee continued to be charged on Capital Commitment after the end of the Investment Period",
    "rate_step_missed": "the Investment Period fee rate continued to apply after the step-down date",
    "day_count_360": "fees were accrued on a 360-day year instead of a 365-day year",
    "offset_missed": "Portfolio Fees received in the quarter were not offset",
    "offset_rate_50": "Portfolio Fees were offset at 50%", "offset_rate_80": "Portfolio Fees were offset at 80%",
    "offset_rate_100": "Portfolio Fees were offset at 100%",
    "carryforward_dropped": "the unapplied offset carried forward from the prior quarter was omitted",
    "side_letter_ignored": "the fee terms of our Side Letter were not applied",
    "amendment_ignored": "the fee change under the Amendment was not applied from its Effective Date",
    "key_person_ignored": "the early termination of the Investment Period following the Key Person Event was not reflected",
    "org_excess_not_reduced": "Organizational Expenses in excess of the cap were not credited against the management fee",
    "invested_capital_stale": "intra-quarter changes in Invested Capital (dispositions/write-offs) were not reflected",
    "hurdle_simple_interest": "the preferred return was computed as simple rather than compound interest",
    "carry_on_total_profit": "carried interest was computed on total cumulative profit without the preferred return and catch-up sequence",
    "catchup_skipped": "the General Partner catch-up tier was not applied",
}


def _cands_en(cands):
    return [" and ".join(EN[h] for h in c["hypotheses"]) for c in cands]


def _carries(res) -> list:
    """결과에 담긴 성과보수 검사 전부(복수 분배). 예전 형식(carry 1건)도 읽는다."""
    if res.get("carries") is not None:
        return res["carries"]
    return [res["carry"]] if res.get("carry") else []


FIELD_EN = {"commitment": "commitment", "initial_closing": "initial closing date", "investment_period_end": "end of investment period",
            "mgmt_rate_ip": "management fee rate (investment period)", "mgmt_rate_post": "management fee rate (post-investment period)",
            "post_ip_basis": "post-investment period fee basis", "day_count": "day count basis", "offset_pct": "fee offset percentage",
            "org_cap_pct": "organisational expenses cap", "hurdle": "preferred return (hurdle)", "carry": "carried interest rate",
            "catchup": "catch-up rate"}


VERIFIED, REVIEWER, UNVERIFIED, UNRECORDED = "원문 검증", "검토자 판단", "미확인", "출처 기록 없음"
BASES = (VERIFIED, REVIEWER, UNVERIFIED, UNRECORDED)


def judgments(s) -> list[dict]:
    """판단 출처 목록(v3.4 항목 5). 출처(basis)는 승인 기록에 저장된 값을 읽고, 메모 글로 추정하지 않는다.
    항목: basis · path · ko(내부 메모 문장) · en(질의서 문장, 넣지 않으면 None) · counted(n_reviewer_judgments에 넣는지).
      · 사람 수정값(edits): 검토자 판단, 1건씩 셈. basis가 없는 예전 기록도 목록 자체가 사람 입력값이므로 같게 셈(v3.3과 같음)
      · 값 직접 입력으로 풀린 보류: 위 수정값이 대신하므로 세지 않고 질의서에도 따로 쓰지 않음(이중 계산 방지)
      · 메모로 풀린 보류: 검토자 판단, 1건
      · MFN 근거 파일 대조: 원문 검증(세지 않음). 행사면 요율 적용 시작일 대조 안 함 = 미확인(질의서에 한 줄)
      · 변경계약 확인 상태: 입력값이면 검토자 판단·의뢰 입력, 아니면 미확인·담당자 확인 사항 — 둘 다 세지 않고 질의서에 넣지 않음(v3.4 항목 2와 같음)
      · basis가 없는 예전 해소 기록: 출처 기록 없음 — 세지 않지만 질의서에 밝히고 '차이 없음'을 쓰지 않음"""
    ap = s.get("approval") or {}
    out = []
    for e in ap.get("edits") or []:
        f = e.get("field")
        out.append({"basis": e.get("basis") or REVIEWER, "path": e.get("path") or "예전 기록(경로 기록 없음)", "counted": True,
                    "ko": f"{FIELD_KO.get(f, f)}: 승인자 입력값 {show_value(f, e.get('new'))} (문서 값 {show_value(f, e.get('old'))}) "
                          f"— 사유: {e.get('reason')}",
                    "en": f"{FIELD_EN.get(f, f)}: value entered by the reviewer ({show_value(f, e.get('new'))}), not taken from the documents"})
    for r in ap.get("resolutions") or []:
        iid, note, basis, path = r.get("issue_id"), str(r.get("note") or ""), r.get("basis"), r.get("path")
        if not basis:
            out.append({"basis": UNRECORDED, "path": "예전 기록", "counted": False,
                        "ko": f"판단 보류 {iid}: 해소 출처가 기록되지 않은 예전 기록 — 메모 \"{note[:120]}\"",
                        "en": f"open point {iid}: basis of resolution not recorded (earlier record; not verified against the documents by this review)"})
            continue
        if path == "직접 입력으로 해소":
            fs = ", ".join(FIELD_KO.get(f, f) for f in r.get("covered_by") or [])
            out.append({"basis": basis, "path": path, "counted": False, "en": None,
                        "ko": f"판단 보류 {iid}: 직접 입력값({fs})으로 해소 — 위 수정값 항목에 포함"})
        elif basis == VERIFIED:
            out.append({"basis": basis, "path": path, "counted": False, "en": None, "ko": f"판단 보류 {iid}: {note[:160]}"})
        else:                                             # 메모로 해소(검토자 판단)
            out.append({"basis": basis, "path": path, "counted": basis == REVIEWER,
                        "ko": f"판단 보류 {iid}: 승인자 메모로 해소 — \"{note[:120]}\"",
                        "en": f"open point {iid}: resolved by the reviewer's note (not verified against the documents by this review)"})
        for u in r.get("unverified") or []:
            out.append({"basis": u.get("basis") or UNVERIFIED, "path": u.get("path") or "-", "counted": False,
                        "ko": f"판단 보류 {iid}: {u.get('what')} — 이 도구가 대조하지 않음",
                        "en": f"open point {iid}: {u.get('en')} (not verified by this review)" if u.get("en") else None})
    ac = (s.get("scope") or {}).get("amendment_check")
    if ac:
        given = ac.get("status") == "담당자 확인(입력값)"
        out.append({"basis": REVIEWER if given else UNVERIFIED, "path": "의뢰 입력" if given else "담당자 확인 사항", "counted": False, "en": None,
                    "ko": f"변경계약 확인 상태 {ac.get('status')}: " + str(ac.get("note") or "").removeprefix("담당자 확인 사항: ")[:160]})
    return out


def reviewer_judgments(s) -> tuple[list[str], list[str]]:
    """사람 판단에 기댄 항목(v3.3): 승인자가 직접 넣은 조건 값, 메모로만 해소한 판단 보류.
    v3.4 항목 5: 메모 첫 문구로 출처를 추정하지 않고 judgments()의 저장된 출처 값으로 고른다(판단 건수에 들어가는 항목만).
    반환: (내부 메모용 한글 목록, 질의서용 영문 목록)."""
    items = [x for x in judgments(s) if x["counted"]]
    return [x["ko"] for x in items], [x["en"] for x in items]


def _qrange(qs) -> str:
    return "" if not qs else qs[0] if len(qs) == 1 else f"{qs[0]}~{qs[-1]}"


def scope_view(s) -> dict:
    """실행 상태 또는 저장된 실행 기록(run.json)에서 검토 범위를 보여 줄 값(v3.4).
    v3.3.0 이전 기록처럼 scope가 없으면 의뢰 범위를 '기록 없음'으로 두고 실제로 검사한 분기만 보여 준다(연간 등으로 소급하지 않음)."""
    res = s.get("results") or {}
    checked = ([q.get("period") or (q.get("quarter") or {}).get("period") for q in res.get("quarters", [])]
               or [x["quarter"]["period"] for x in s.get("statements", []) if isinstance(x, dict) and x.get("quarter")])
    sc = s.get("scope")
    base = {"checked_quarters": checked, "expected_quarters": None, "period_start": None, "period_end": None,
            "amendment_check": None}
    if not sc:
        return {**base, "specified": False, "source": "기록 없음",
                "label": f"의뢰 범위 기록 없음(v3.3.0 이전 실행) · 실제 검사 분기 {_qrange(checked) or '없음'}"}
    base["amendment_check"] = sc.get("amendment_check")
    if not sc.get("period_start"):
        return {**base, "specified": False, "source": "미지정",
                "label": f"의뢰 범위 미지정 — 실제로 검사한 분기: {_qrange(checked) or '없음'} / "
                         "연간 검토라면 --review-from/--review-to 지정 필요"}
    return {**base, "specified": True, "source": "의뢰 입력", "period_start": sc["period_start"], "period_end": sc["period_end"],
            "expected_quarters": sc.get("expected_quarters"),
            "label": f"의뢰 범위 {sc['period_start']}~{sc['period_end']} ({_qrange(sc.get('expected_quarters') or [])}) · "
                     f"실제 검사 분기 {_qrange(checked) or '없음'}"}


def _investor_shown(s):
    """(비교용 소문자 값, 보고서에 적힌 표기). 보고서 명의가 검토 대상과 같은 투자자·클래스일 때만 그 표기를 쓴다(C, 표시 전용)."""
    from .resolve import match_party
    inv = s.get("investor") or ""
    for x in s.get("statements") or []:
        name = ((x.get("identity") or {}).get("investor") or "").strip()
        if inv and name and match_party(name, inv) == "same":
            return inv, name
    return inv, inv


def _ev_lines(items, indent) -> list[str]:
    return [f"{indent}- {EV.ko_line(x)}" for x in items] or [f"{indent}- 근거 조항 없음(이 계산에 쓰인 해당 조건이 없음)"]


def _ev_en(items, head) -> str:
    if not items:
        return ""
    return f"\n   {head}:" + "".join(f"\n   - {EV.en_line(x)}" for x in items)


def build(s) -> dict:
    """내부 검토 메모(review_md, 한글)와 운용사 질의서 초안(letter_md, 영문)을 '같은 이슈 목록'에서 따로 만든다.
    두 문서를 한 파일에 섞지 않는다(2026-12 외부 검증 H: 웹 '전체 복사'가 내부 메모까지 복사하던 문제)."""
    res, ap = s["results"], s["approval"]
    led, carries = res["ledger"], _carries(res)
    # 확인 필요 = 청구액 차이가 있거나 보고서 자체 산식 오류가 있는 분기 + 차이가 있는 분배 + 과거 이력 차이(2026-12 외부 검증 H)
    issue_q = [q for q in res["quarters"] if q["flag"] or q["integrity"]]
    flag_c = [c for c in carries if c["flag"]]
    # 과거 분배 이력: 여러 분배 보고서에 반복된 같은 과거 분배는 한 번만, 건별로 판정(v3.1, 평가자 보완 ⑥)
    from .calc import history_ledger
    hist = res.get("history") or history_ledger(carries)
    hist_f = hist["flagged"]
    n_issues = len(issue_q) + len(flag_c) + (1 if hist_f else 0)
    # 검사하지 못한 항목 수: 고정값이 아니라 검사 대장·줄 단위 판독 결과로 직접 센다(v3.1, 평가자 보완 ⑧).
    # 0이 아니면 아래에서 '차이 없음' 문구를 쓰지 않고, agent.report_gaps가 완료를 막는다.
    n_unverified = sum(cv.get("status") not in ("match", "mismatch") for cv in res.get("coverage", [])) + \
        sum((x.get("line_check") or {}).get("unparsed_numeric", 0) +
            abs((x.get("line_check") or {}).get("distribution_sections", len(x.get("distributions", []))) - len(x.get("distributions", [])))
            for x in s["statements"])
    sv = scope_view(s)
    L = [f"# {s['fund_id']} 보수 검증 결과 (내부 검토용)", ""]
    if not sv["specified"]:                                  # v3.4: 범위 미지정은 맨 위에 눈에 띄게
        L += [f"> **⚠ {sv['label']}**", "> 받은 보고서의 분기만 검사했으며, 그 밖의 분기를 검토했다는 뜻이 아님.", ""]
    else:
        L.append(f"- 검토 범위: {sv['label']}")
    L += [f"- 조건표: {s['terms_source']} · 승인자 {ap['approver']} · {ap['approved_at']} · 문서 지문 {ap['docset_hash'][:12]}…",
          # v3.4 항목 4: 조건 승인과 결과 발행 승인은 다르다(이 메모가 작성될 때는 언제나 결과 초안)
          f"- 결과 상태: 결과 초안(작성 시점에 결과 발행 승인 없음). 조건 승인 v{ap.get('version') or ap.get('pending_version')}"
          f"(ID {str(ap.get('approval_id') or ap.get('pending_id') or '-')[:12]}…)은 계약조건 승인이며 이 결과의 승인이 아님. "
          "현재 발행 승인 여부는 STATUS.json·latest.json 기준",
         f"- 검증 분기: {', '.join(x['quarter']['period'] for x in s['statements'])}"
         + (f" · 검사한 분배: {', '.join(c['date'] for c in carries)}" if carries else " · 검토 기간 분배 없음(성과보수 검사 대상 없음)"),
         f"- 확인 필요 {n_issues}건: 관리보수 {len(issue_q)}개 분기(산식 오류 포함)" + (f", 성과보수 {len(flag_c)}건" if flag_c else "")
         + (f", 과거 분배 이력 1건(차이 있는 과거 분배 {len(hist_f)}건을 한 질의로 묶음)" if hist_f else ""),
         f"- 검사하지 못한 항목 {n_unverified}건" + (" (모든 검사 항목 판정 완료)" if not n_unverified else " → 완료로 처리하지 않음")]
    # v3.2.1: 최종 분배인데 계약에 클로백 조항이 없는 경우 — 최종 정산은 검사 항목 밖(미검토)임을 따로 표시(금액·건수에는 넣지 않음)
    fsu = s["resolution"].get("final_settlement_unreviewed") or []
    rj_ko, rj_en = reviewer_judgments(s)
    jl = judgments(s)                                        # v3.4 항목 5: 저장된 출처 값별 목록
    letter_basis = [x["en"] for x in jl if x.get("en")]      # 질의서 'Basis of this review'에 밝힐 줄(검토자 판단·미확인·출처 기록 없음)
    jcount = {b: sum(x["basis"] == b for x in jl) for b in BASES}
    if sv.get("amendment_check"):                           # v3.4: 완료를 막지 않지만 사람이 확인할 일로 남긴다
        ac = sv["amendment_check"]
        L.append(f"- 담당자 확인 사항(변경계약 확인 상태: {ac['status']}): " + (ac["note"].removeprefix("담당자 확인 사항: ")))
    if rj_ko:                                               # v3.3: 사람 판단에 기댄 항목 — 외부 초안에서 '차이 없음'을 단정하지 않음
        L.append(f"- 사람 판단에 기댄 항목 {len(rj_ko)}건(질의서 초안에 밝히고 '차이 없음'을 단정하지 않음): " + " / ".join(rj_ko))
    if fsu:
        L.append(f"- 최종 분배 정산 미검토: {', '.join(x['date'] for x in fsu)} 분배가 최종 분배로 표시됨. 계약 문서에서 클로백(성과보수 반환) 조항을 "
                 "찾지 못해 반환 의무·금액을 부과하지 않았고, 최종 정산은 이 도구가 검토하지 않음 → 별도 수기 확인")
    L += ["",
         "## 기간 전체 영향 (따로 집계, 서로 더하지 않음)", "",
         "| 항목 | 금액 | 성격 |", "|---|---:|---|",
         f"| ① 순 관리보수 청구 차이 누계 | {usd(led['net_fee_overbilled_total'])} | 청구액 − 재계산액(기간 중 발생액). 실제 지급 여부는 지급 증빙으로 따로 확인 |",
         f"| ② 종료 시점 상계 이월 잔액 부족분 | {usd(led['carryforward_shortfall_end'])} | 앞으로 차감받을 권리 감소(미실현, 확정 손실 아님) |"]
    for c in carries:
        L.append(f"| ③ {c['date']} 분배 성과보수 청구 차이 | {usd(c['diff'])}{'' if c['flag'] else ' (허용오차 이내)'} | 청구액 − 재계산액(+는 GP가 더 청구) |")
    if not carries:
        L.append("| ③ 성과보수 청구 차이 | 해당 없음 | 검토 기간 분배 없음(검사 대상 없음) |")
    if hist["items"]:
        L.append(f"| ④ 과거 분배 이력(중복 제거 {len(hist['items'])}건) | 차이 {len(hist_f)}건 · 순합 {usd(hist['net'])} | "
                 "건별 표 참조. 순합이 0이어도 개별 차이는 확인 대상이며, 차이의 절댓값 합은 손실액이 아님 |")
    L += ["", f"가정: 첫 분기 기초 이월 잔액({usd(led['opening_cf_assumed'])})과 보고서의 투자잔액·투자 변동은 운용사 보고서 값을 사실로 사용.",
          "기준수익률 복리는 (1+h)^(경과일/365) 관행으로 계산. 분배마다 그 분배일까지의 납입만 계산에 사용.", "", "## 적용 조건 결정 메모", ""]
    inv_key, inv_name = _investor_shown(s)                   # C: 메모에는 비교용 소문자 값 대신 보고서 표기
    shown = (lambda t: t.replace(f"'{inv_key}'", f"'{inv_name}'")) if inv_key and inv_name != inv_key else (lambda t: t)
    L += [f"- {shown(n)}" for n in s["resolution"]["notes"]]
    exc = s["resolution"].get("excluded_documents") or []
    if exc:                                                  # v3.4: 대상이 다른 서신은 적용하지 않았다는 사실과 이유
        L += ["", "## 적용하지 않은 문서 (검토 대상이 아님)", "", "| 문서 | 수신인 | 이유 |", "|---|---|---|"]
        L += [f"| {e['doc']} | {e['addressee']} | {shown(e['reason'])} → 조건표에 넣지 않음 |" for e in exc]
        L.append("이 서신이 검토 대상에게도 적용돼야 한다면, 검토 대상을 수신인으로 하는 서신을 받아 다시 실행.")
    mfn = [r for r in ap.get("resolutions") or [] if r.get("mfn_exercised") and isinstance(r.get("evidence"), dict)]
    if mfn:                                                  # v3.4: MFN 근거를 대상·펀드·확인일·증명 기간에 연결해 보여 준다
        L += ["", "## MFN 근거", "", "| 판단 | 확인 대상 | 참조란 | 펀드 | 확인일 | 증명 기간 | 이번 검토 기간 | 근거 문장 |",
              "|---|---|---|---|---|---|---|---|"]
        for r in mfn:
            e = r["evidence"]
            L.append(f"| {'행사' if r['mfn_exercised'] == 'yes' else '미행사'} | {e.get('subject') or '-'} | {', '.join(e.get('cc') or []) or '-'} | "
                     f"{e.get('fund') or '-'} | {e.get('confirmed_on') or '-'} | {e.get('covers_from') or '처음'}~{e.get('covers_to') or '-'} | "
                     f"{e.get('required_from') or '-'}~{e.get('required_to') or '-'} | {e.get('file')} {e.get('where')} \"{str(e.get('quote'))[:90]}\" |")
        for r in mfn:                                        # v3.4 항목 3: 행사 요율이 검토 기간의 어느 날부터 적용됐는지
            for a in r.get("mfn_rate_applies") or []:
                ko = FIELD_KO.get(a["field"], a["field"])
                L.append(f"- 행사 요율 적용: {ko} — 이 요율이 쓰이는 {a['used_from']}~{a['used_to']} 전체" if a["full"] else
                         f"- 행사 요율 적용: {ko} {a['from']}부터 {a['to']}까지(이 요율이 쓰이는 {a['used_from']}~{a['used_to']} 중 일부 — "
                         f"{a['from']} 전에는 기존 요율)")
        if any(r["mfn_exercised"] == "yes" for r in mfn):
            L.append("※ 한계: MFN 행사의 경우, 승인자가 입력한 요율이 적용되는 분기(수정값의 적용 시작일)와 확인서의 증명 기간을 "
                     "이 도구가 대조하지 않음 → 행사 시점과 요율 적용 시작일의 일치는 승인자 판단.")
    if jl:                                                   # v3.4 항목 5: 판단 출처(저장된 값, 메모 글로 추정하지 않음)
        L += ["", "## 판단 출처", "", "| 출처 | 건수 | 항목(처리 경로) |", "|---|---:|---|"]
        for b in BASES:
            its = [x for x in jl if x["basis"] == b]
            if its:
                L.append(f"| {b} | {len(its)} | " + " / ".join(f"{x['ko']} ({x['path']})".replace("|", "/") for x in its) + " |")
        if jcount[REVIEWER] != len(rj_ko):
            L.append("")                                     # 빈 줄: 아래 설명이 표의 한 행으로 읽히지 않게
            L.append(f"※ 표의 검토자 판단 {jcount[REVIEWER]}건과 위 '사람 판단에 기댄 항목' {len(rj_ko)}건이 다른 이유: 직접 입력으로 풀린 보류는 "
                     "그 수정값과 같은 판단이라 한 번만 세고, 변경계약 확인 상태(의뢰 입력)는 질의서 대상이 아니라 세지 않음.")
    if ap["edits"] or ap["resolutions"]:
        L += ["", "## 승인자 수정·판단 기록", ""]
        L += [f"- {FIELD_KO[e['field']]}: {show_value(e['field'], e['old'])} → {show_value(e['field'], e['new'])} (사유: {e['reason']})"
              + (f" ※ 원문 값을 승인자가 덮어씀: {e['overrides_source']['doc']} {e['overrides_source']['section']} 값 "
                 f"{show_value(e['field'], e['overrides_source']['value'])}"
                 if e.get("overrides_source") else "") for e in ap["edits"]]
        L += [f"- 해소: {r['issue_id']} — {r['note']} [출처: {r.get('basis') or UNRECORDED}"
              + (f" · {r['path']}" if r.get("path") else "") + "]" for r in ap["resolutions"]]
    # C: 원인마다 근거 조항 — 그 분기(분배일) 계산에 실제로 적용된 조건표 항목만(evidence.py). 원인 미상·산식 오류에는 붙이지 않음
    tl = ap.get("timeline") or {}
    qinfo = {x["quarter"]["period"]: x["quarter"] for x in s["statements"]}
    qev = lambda q, c: EV.quarter_evidence(tl, qinfo[q["period"]], c["hypotheses"]) if q["period"] in qinfo else []
    cev = lambda cr, c: EV.carry_evidence(tl, EV.carry_dates(cr), c["hypotheses"])
    L += ["", "## 분기별 내부 검토", ""]
    for q in res["quarters"]:
        if not q["flag"] and not q["integrity"]:
            L.append(f"### {q['period']} — 청구 4개 항목 재계산과 일치"); continue
        L.append(f"### {q['period']}")
        for r in q["rows"]:
            if r["flag"]:
                L.append(f"- {r['label']}: 청구 {usd(r['billed'])} / 재계산 {usd(r['expected'])} → 차이 {usd(r['diff'])}")
        for i in q["integrity"]:
            L.append(f"- 보고서 자체 산식 점검: {i}")
        dg = q["diagnosis"]
        if q["integrity"] and dg["status"] == "ok":
            L.append("- 보고서 숫자끼리의 산식 문제 — 계약 조항과 무관(근거 조항 없음)")
        if dg["status"] == "explained":
            c = dg["candidates"][0]
            L.append(f"- 원인 후보(금액 재현됨, 확정 아님): {' + '.join(c['ko'])}")
            L.append("  - 근거(이 분기 계산에 적용된 조항):")
            L += _ev_lines(qev(q, c), "    ")
        elif dg["status"] == "ambiguous":
            L.append(f"- 원인 확정 불가: 아래 {len(dg['candidates'])}개 설명이 모두 청구액을 정확히 재현 → 운용사에 어느 쪽인지 확인 요청")
            for k, c in enumerate(dg["candidates"], 1):
                L.append(f"  - 후보 {k}: {' + '.join(c['ko'])} — 근거(이 분기 계산에 적용된 조항):")
                L += _ev_lines(qev(q, c), "    ")
        elif dg["status"] == "unexplained":
            L.append("- 원인 미상: 진단 가설로 재현되지 않음 → 담당자 검토, 운용사에 상세 계산 요청 "
                     "(재현되는 설명이 없어 근거 조항을 붙이지 않음)")
    for c in carries:
        L += ["", f"### 성과보수(누적 워터폴) — {c['date']} 분배 ({c.get('period', '')} 보고서)",
              f"- 분배 {usd(c['gross'])}: 청구 {usd(c['billed'])} / 재계산 {usd(c['expected']['gp_carry'])} → 차이 {usd(c['diff'])}"
              + ("" if c["flag"] else " (허용오차 이내)")]
        if c["flag"]:
            if c["status"] == "explained":
                L.append(f"- 원인 후보(재현됨): {c['candidates'][0]['ko'][0]}")
                L.append("  - 근거(분배일 계산에 적용된 조항):")
                L += _ev_lines(cev(c, c["candidates"][0]), "    ")
            elif c["status"] == "ambiguous":
                L.append("- 원인 확정 불가: " + " / ".join(x["ko"][0] for x in c["candidates"]))
                for k, x in enumerate(c["candidates"], 1):
                    L.append(f"  - 후보 {k}: {x['ko'][0]} — 근거(분배일 계산에 적용된 조항):")
                    L += _ev_lines(cev(c, x), "    ")
            else:
                L.append("- 원인 미상 → 사람 검토 (재현되는 설명이 없어 근거 조항을 붙이지 않음)")
        for h in c["history"]:
            if h.get("checked_separately"):
                L.append(f"- 과거 분배 {h['date']}: 이번 검토 기간에 따로 검사한 분배(과거 이력 장부에서 제외)")
    if hist["items"]:
        L += ["", "### 과거 분배 이력 (중복 제거 · 건별 판정)", "",
              "| 과거 분배일 | 총분배 | 실제 GP 지급 | 모델 재계산 | 차이 | 판정 |", "|---|---:|---:|---:|---:|---|"]
        L += [f"| {x['date']} | {usd(x['gross'])} | {usd(x['actual_gp'])} | {usd(x['model_gp'])} | {usd(x['diff'])} | "
              f"{'확인 필요' if x['flag'] else '일치'} |" for x in hist["items"]]
        L.append(f"- 순합 {usd(hist['net'])} (개별 차이의 합계. 절댓값을 더한 손실액으로 보지 않음)")
    unparsed = [(x["quarter"]["period"], u) for x in s["statements"] for u in x.get("unparsed_text", [])]
    if unparsed:
        L += ["", "## 판독하지 못한 문장 (숫자 없음 · 계산에 쓰지 않음)", "",
              "보고서에 아래 문장이 있었으나 알려진 항목이 아니어서 읽지 않았습니다. 숫자가 없어 금액에는 영향이 없지만, 내용을 확인하십시오.", ""]
        L += [f"- {p} {u}" for p, u in unparsed]
    review = "\n".join(L) + "\n"
    # ---------------- 질의서 (영문, 외부 발송용 초안) — 위와 같은 이슈 목록(issue_q, flag_c, hist_c)에서만 만든다
    items = []
    for q in issue_q:
        parts = [f"{r['label_en']} billed {usd(r['billed'])} vs. our calculation {usd(r['expected'])} (difference {usd(r['diff'])})"
                 for r in [{**r, "label_en": {"gross_fee": "gross management fee", "offset_applied": "fee offset applied",
                                              "net_fee": "net management fee", "cf_end": "offset carryforward balance"}[r["field"]]}
                           for r in q["rows"] if r["flag"]]]
        txt = f"{q['period']}: " + "; ".join(parts) + "." if parts else f"{q['period']}:"
        for it in q.get("integrity_items", []):
            txt += f" The statement itself shows an internal inconsistency: {it['en']}."
        dg = q["diagnosis"]
        if dg["status"] == "explained":
            txt += f"\n   Our recalculation reproduces your figure exactly if {_cands_en(dg['candidates'])[0]}. Please confirm the basis applied."
            txt += _ev_en(qev(q, dg["candidates"][0]), "Provision(s) applied in our recalculation")
        elif dg["status"] == "ambiguous":
            txt += "\n   Our recalculation reproduces your figure under each of the following assumptions: " + "; OR ".join(_cands_en(dg["candidates"])) + ". Please confirm which basis was applied."
            for k, (c, en) in enumerate(zip(dg["candidates"], _cands_en(dg["candidates"])), 1):
                txt += _ev_en(qev(q, c), f"Provision(s) applied in our recalculation under assumption ({k}) that {en}")
        elif dg["status"] == "unexplained":
            txt += "\n   We were unable to reconcile this difference. Please provide the detailed fee calculation."
        elif q["integrity"]:
            txt += "\n   Please confirm the correct figures for this statement."
        items.append(txt)
    for c in flag_c:
        t = (f"Distribution of {c['date']}: carried interest billed {usd(c['billed'])} vs. our cumulative waterfall calculation "
             f"{usd(c['expected']['gp_carry'])} (difference {usd(c['diff'])}).")
        t += ("\n   Your figure is reproduced if " + "; OR ".join(_cands_en(c["candidates"])) + ". Please provide the waterfall calculation."
              if c["candidates"] else "\n   Please provide the waterfall calculation.")
        if len(c["candidates"]) == 1:
            t += _ev_en(cev(c, c["candidates"][0]), "Provision(s) applied in our recalculation")
        elif len(c["candidates"]) > 1:
            for k, (x, en) in enumerate(zip(c["candidates"], _cands_en(c["candidates"])), 1):
                t += _ev_en(cev(c, x), f"Provision(s) applied in our recalculation under assumption ({k}) that {en}")
        items.append(t)
    if hist_f:
        items.append("Prior distributions: carried interest actually paid differs from our recalculation for the following distribution(s): "
                     + "; ".join(f"{x['date']} (paid {usd(x['actual_gp'])} vs. our calculation {usd(x['model_gp'])}, difference {usd(x['diff'])})"
                                 for x in hist_f)
                     + f". The net of all prior-distribution differences is {usd(hist['net'])}; each individual difference nonetheless requires "
                       "explanation. Please provide a reconciliation of carried interest paid to date.")
    qlist = [x["quarter"]["period"] for x in s["statements"]]
    if sv["specified"]:
        span = f"for the review period {sv['period_start']} to {sv['period_end']} ({', '.join(qlist)})"
        where = "in the period"
    else:
        # v3.4: 범위를 지정하지 않았으면 받은 분기 '만' 검토했다고 쓴다(지정하지 않은 기간까지 검토한 것처럼 읽히는 문구 금지)
        span = f"for the quarters {_qrange(qlist).replace('~', '–')} only; no review period was specified and no other quarter is covered,"
        where = "listed above"
    E = ["[DRAFT - prepared for internal review; not to be sent without separate approval]", "",
         f"Re: {s['fund_id']} — Request for clarification of fees billed", "", "Dear Investor Relations Team,", "",
         "As part of our routine fee validation, we independently recalculated the amounts in your capital account statements "
         f"{span} under the Limited Partnership Agreement and related documents.", ""]
    if items or n_unverified:
        E += ["We would appreciate your clarification on the following:", ""] + [f"{k}. {t}" for k, t in enumerate(items, 1)]
        E += ["", "Please provide supporting calculations within 15 business days."]
    elif letter_basis:
        # v3.3: 사람 판단(직접 넣은 값·메모 해소)에 기댄 결과는 '차이 없음'으로 단정하지 않는다
        # v3.4 항목 5: 출처가 기록되지 않은 예전 해소 기록, 이 도구가 대조하지 않은 항목(미확인)도 같다
        E += ["Apart from the points listed under 'Basis of this review' below, every management fee quarter" + (" and distribution" if carries else "") +
              f" {where} was recalculated and agreed within tolerance."]
    else:
        # '차이 없음'은 모든 검사 항목을 판정한 경우에만 쓴다(검사하지 못한 항목이 있으면 report 단계에 오지 않음)
        E += ["No discrepancies identified: every management fee quarter" + (" and distribution" if carries else "") +
              f" {where} was recalculated and agreed within tolerance."]
    if letter_basis:
        E += ["", "Basis of this review: the following point(s) rely on the reviewer's judgment or on values entered by the reviewer, "
              "rather than on figures this review confirmed from the documents:"] + [f"- {x}" for x in letter_basis]
    if fsu:                                                 # v3.2.1: 최종 정산을 검토하지 않았다는 사실을 초안에도 밝힌다(판단·금액 제시 없음)
        E += ["", f"Note: the distribution of {', '.join(x['date'] for x in fsu)} is marked as the final distribution. "
              "We did not identify a clawback provision in the documents provided, and this review does not cover any final settlement "
              "(clawback) obligations; we have not assessed whether any such obligation arises."]
    E += ["", "Kind regards,", "[LP Fee Validation Team]"]
    return {"review_md": review, "letter_md": "\n".join(E) + "\n",
            "summary": {"n_issues": n_issues, "n_unverified": n_unverified, "n_reviewer_judgments": len(rj_ko),
                        # v3.4 항목 5: 출처별 건수(판단 출처 표와 같음), 출처가 기록되지 않은 예전 해소 기록 수
                        "judgment_basis": jcount, "n_basis_unrecorded": jcount[UNRECORDED],
                        # v3.4: 의뢰 범위를 지정했는지, 그리고 검토 범위(지정 기간·예상 분기·실제 검사 분기)
                        "scope_specified": sv["specified"],
                        "review_scope": {k: sv[k] for k in ("source", "period_start", "period_end", "expected_quarters", "checked_quarters", "label")},
                        "n_quarters_checked": len(res["quarters"]), "n_distributions_checked": len(carries),
                        "net_fee_overbilled_total": led["net_fee_overbilled_total"],
                        "carryforward_shortfall_end": led["carryforward_shortfall_end"],
                        # 분배가 없으면 0이 아니라 None(검사 대상 없음) — 확인하지 않은 금액을 0으로 쓰지 않는다
                        # v3.2: carry_diff는 검사한 분배의 '실제' 차이 합계(허용오차 이내의 작은 차이도 그대로). 확인 필요로 표시한
                        # 분배만의 합계는 carry_diff_flagged. (v3.1은 표시한 분배만 더해, 메모에는 0.50인데 요약은 0.00이었다)
                        "carry_diff": str(money(sum((D(c["diff"]) for c in carries), D(0)))) if carries else None,
                        "carry_diff_flagged": str(money(sum((D(c["diff"]) for c in flag_c), D(0)))) if carries else None,
                        # 표시 상태(v3.1): checked=계산함(0이면 0.00) / none=검사 대상 없음(값 None). 미검증 항목이 있으면 보고서가 만들어지지 않는다
                        "carry_check": "checked" if carries else "none", "history_check": "checked" if hist["items"] else "none",
                        # 과거 분배 이력: 중복 제거한 장부의 순합(과거 분배가 없으면 None), 건별 판정 목록
                        "history_gp_diff": hist["net"],
                        "history_items": [{"date": x["date"], "diff": x["diff"], "flag": x["flag"]} for x in hist["items"]],
                        "carries": [{"date": c["date"], "id": c.get("dist_id"), "flag": c["flag"], "diff": c["diff"], "history_flag": c["history_flag"]} for c in carries]}}
