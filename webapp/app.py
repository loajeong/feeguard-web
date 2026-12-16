"""FeeGuard 웹 화면 (Streamlit) — 화면만 담당한다. 계산·판독·승인은 feeguard.runner, 그 앞뒤 처리는 webapp/core.py.

실행:  streamlit run webapp/app.py
· 버튼을 누르면 '할 일'을 세션에 넣고 화면을 다시 그린다 → 실행하는 동안 모든 버튼·입력칸을 잠근 채 그린 뒤 맨 끝에서 실행한다.
· 결과는 작업 폴더에서 매번 다시 읽는다(core.load_view). 작업 ID는 화면에 글자로 보여 주지 않는다.
· 금액(천 단위 쉼표)·비율(%)·조건표의 영어 값(한국어 이름)은 보여 줄 때만 바꾼다. 저장된 값은 그대로.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

if hasattr(time, "tzset"):                        # 리눅스 서버(UTC)에서만: 화면·작업 로그 시각을 한국 시간으로
    os.environ["TZ"] = "KST-9"
    time.tzset()

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:                     # `streamlit run webapp/app.py`로 켜도 feeguard·webapp을 찾게
    sys.path.insert(0, str(ROOT))

import streamlit as st                            # noqa: E402

from feeguard.terms import FIELD_KO              # noqa: E402
from webapp import core                           # noqa: E402
from webapp.display import field_value, kind_ko, money, show, value_from_screen   # noqa: E402

BASE = core.DEFAULT_BASE
st.set_page_config(page_title="FeeGuard 보수 검증 — 웹 시연", layout="wide")


@st.cache_resource(show_spinner="합성 시연 자료를 준비하는 중…")
def _seed():
    return core.seed_funds(BASE)


# ============================================================ 세션과 요청
S = st.session_state
for k, v in (("sid", None), ("jid", None), ("pending", None), ("msg", None), ("err", None), ("gone", False), ("up_n", 0)):
    S.setdefault(k, v)


def ask(action: str, **kw):
    """버튼 → 할 일 등록(1회용 번호 포함) → 다시 그리기. 실제 실행은 화면을 잠근 채 맨 끝에서 한다."""
    if S.pending:
        return
    S.pending = {"action": action, "kw": kw, "token": core.new_token()}
    S.msg = S.err = None
    st.rerun()


def _ensure_space():
    if S.sid:
        try:
            core.space_dir(BASE, S.sid)
        except core.SpaceGone:
            S.sid = None
    if not S.sid:
        S.sid = core.new_space(BASE)               # 방문자 공간은 첫 실행·첫 업로드 때 만든다


def _execute(p: dict):
    try:
        a, kw = p["action"], p["kw"]
        if a == "new_case":
            _ensure_space()
            S.jid = core.new_job(BASE, S.sid, kw["case"])
            r = core.run_action(BASE, S.sid, S.jid, p["token"], "start")
        elif a == "new_upload":
            _ensure_space()
            S.jid = core.new_job(BASE, S.sid, None)
            r = {"message": "새 업로드 작업을 만들었습니다. 계약 문서와 분기 보고서를 올린 뒤 [실행]을 누르세요."}
        elif a == "restart_inputs":                # 파일은 다시 올리지 않고 투자자·의뢰 기간만 고쳐 새 작업으로
            S.jid = core.new_job_from(BASE, S.sid, S.jid)
            r = core.run_action(BASE, S.sid, S.jid, p["token"], "start", **kw)
        else:
            r = core.run_action(BASE, S.sid, S.jid, p["token"], a, **kw)
        if a == "upload":
            S.up_n += 1                            # 올린 뒤 파일 고르기 칸을 비운다
        S.msg = r["message"]
        S.gone = False
    except core.SpaceGone as e:
        S.gone, S.err, S.jid = True, str(e), None
    except core.WebError as e:
        S.err = str(e)
        if p["action"] == "upload":
            S.up_n += 1
    finally:
        S.pending = None


def _restart():
    S.sid = S.jid = S.msg = S.err = None
    S.gone = False


def _upload_panel(view, busy):
    """업로드 작업의 파일 올리기(계약 문서 · 분기 보고서 · MFN 근거 자료)."""
    st.markdown("**파일 올리기** — PDF 또는 UTF-8 TXT, 파일당 5MB, 방문자당 전체 20MB. 같은 이름(확장자만 다른 것 포함)은 받지 않습니다.")
    ups = view.get("uploads") or {}
    for kind, (label, limit) in core.UPLOAD_KINDS.items():
        names = ups.get(kind) or []
        st.caption(f"{label}({len(names)}/{limit}): " + ("" if names else "없음"))
        for i, name in enumerate(names):               # 올린 파일 하나씩 빼기(이 작업 폴더의 파일만)
            a, b = st.columns([5, 1])
            a.markdown(f"- {name}")
            if b.button("빼기", key=f"rm_{kind}_{i}", disabled=busy):
                ask("remove", kind=kind, name=name)
        files = st.file_uploader(f"{label} 고르기", accept_multiple_files=True, key=f"up_{kind}_{S.up_n}", disabled=busy,
                                 max_upload_size=core.MAX_FILE_BYTES // (1024 * 1024))
        if files and st.button(f"{label} 올리기", key=f"upload_{kind}", disabled=busy):
            ask("upload", kind=kind, files=[(f.name, f.getvalue()) for f in files])


def _inputs_form(key, view, label):
    """투자자·의뢰 기간·변경계약 확인 내용 입력 칸."""
    with st.form(key):
        inv = st.text_input("검토 대상 투자자(보고서에 적힌 이름)", value=view.get("investor") or "", disabled=busy)
        per = view.get("period") or ["2026-01-01", "2026-12-31"]
        a, b = st.columns(2)
        frm = a.text_input("의뢰 기간 시작일(분기 시작일)", value=per[0], disabled=busy)
        to = b.text_input("의뢰 기간 종료일(분기 말일)", value=per[1], disabled=busy)
        am = st.text_input("변경계약 확인 내용(선택, 예: 운용사 확인 결과 추가 변경계약 없음)", value=view.get("amendments") or "", disabled=busy)
        go = st.form_submit_button(label, disabled=busy)
    return go, {"investor": inv, "period_from": frm, "period_to": to, "amendments": am}


# ============================================================ 화면
_seed()
view = None
if S.jid and S.sid:
    try:
        view = core.load_view(BASE, S.sid, S.jid)
    except core.SpaceGone as e:
        S.gone, S.err, S.jid = True, str(e), None
busy = bool(S.pending) or bool(view and view.get("running"))

st.markdown("### FeeGuard 사모펀드 보수 검증 — 웹 시연")
st.warning("**합성 자료 시연용**입니다. 실제 계약서나 개인정보를 올리지 마세요. 결과와 질의서는 **초안**이며 이 도구는 아무것도 발송하지 않습니다. "
           "계약 판독은 **규칙 판독**입니다(Claude API를 부르지 않음). 계산은 코드가 하고, 사람 승인 전에는 계산하지 않습니다.")

if S.gone:
    st.info(S.err or core.GONE_MESSAGE)
    if st.button("다시 시작", key="restart", disabled=busy):
        _restart()
        st.rerun()
if S.err and not S.gone:
    st.error(show(S.err))
if S.msg:                           # 초록색은 완료일 때만. 자료 대기·보류·중단·반려는 노란색, 그 밖의 안내는 파란색
    box = (st.success if S.msg.startswith("완료") else
           st.warning if S.msg.startswith(("자료 대기", "상태:", "반려")) or "펀드 ID가" in S.msg else st.info)
    box(show(S.msg))
if S.pending:
    st.info("실행 중입니다. 끝날 때까지 버튼과 입력칸이 잠깁니다…")

# ------------------------------------------------------------ 1. 입력
with st.expander("1. 입력 — 준비된 합성 사례 또는 내 문서 올리기", expanded=view is None):
    t_case, t_up = st.tabs(["준비된 합성 사례", "내 문서 올리기(합성 자료만)"])
    with t_case:
        st.caption("시연 순서: 장면 1 → 장면 2 → 장면 3. 각 사례는 고정된 투자자·의뢰 기간으로 실행합니다. 누를 때마다 새 작업으로 처음부터 시작합니다.")
        for key in core.CASE_ORDER:
            c = core.CASES[key]
            a, b = st.columns([4, 1])
            a.markdown(f"**{c['title']}**  \n{c['about']}  \n<small>" + show(f"펀드 {c['fund']} · 투자자 {c['investor']} · 의뢰 기간 "
                                                                             f"{c['period'][0]} ~ {c['period'][1]}") + "</small>",
                       unsafe_allow_html=True)
            if b.button("이 사례로 새로 시작", key=f"start_{key}", disabled=busy):
                ask("new_case", case=key)
    with t_up:
        st.caption("실제 계약서나 개인정보는 올리지 마세요. 아래 합성 예시 묶음을 내려받아 압축을 풀고 폴더별로 올려 볼 수 있습니다. "
                   f"예시의 투자자 이름: {core.LP_NAME} · 의뢰 기간 2026-01-01 ~ 2026-12-31")
        for which, about in core.EXAMPLES.items():
            st.download_button(f"예시 내려받기: {about}", core.example_zip(BASE, which), file_name=f"feeguard_example_{which}.zip",
                               mime="application/zip", key=f"example_{which}", disabled=busy)
        if st.button("업로드한 문서로 새 작업", key="new_upload", disabled=busy):
            ask("new_upload")

if view is None:
    if S.pending:
        _execute(S.pending)
        st.rerun()
    st.stop()

# ------------------------------------------------------------ 2단: 왼쪽 작업 로그 / 오른쪽 단계별 화면
left, right = st.columns([2, 3], gap="large")
with left:
    st.markdown("#### 작업 로그")
    st.caption("단계가 끝난 뒤 한 번에 표시합니다(실시간 중계 아님). 지난 검사의 기록도 그대로 남깁니다.")
    lv = {"✓": "✅", "✗": "⛔", "!": "⚠️"}
    for e in view.get("events") or []:
        st.markdown(f"{lv.get(e.get('level'), '•')} `{e.get('t')}` **{e.get('stage')}** · {e.get('tool')}  \n{show(e.get('msg'))}")

with right:
    st.markdown(f"#### {view['case_title']}")
    if view.get("case_about"):
        st.caption(view["case_about"])
    st.markdown(f"상태: **{view['status_label']}**")
    if view.get("period"):
        st.caption(show(f"펀드 {view.get('fund_id') or '(계약서에서 읽는 중)'} · 투자자 {view.get('investor')} · "
                        f"의뢰 기간 {view['period'][0]} ~ {view['period'][1]}"))
    ex = view.get("explain")
    if ex:
        with st.container(border=True):
            st.markdown("**적용한 근거**  \n" + "  \n".join(f"- {show(b)}" for b in ex["basis"]))
            st.markdown(f"**판정 이유**  \n{show(ex['reason'])}")
            st.markdown(f"**다음에 필요한 조치**  \n{show(ex['next'])}")
    elif not view.get("has_run"):
        st.info("계약 문서와 분기 보고서를 올리고 투자자·의뢰 기간을 넣은 뒤 [실행]을 누르세요." if view["case"] is None else view["next_step"])

    # ---------------------------------------------------- 업로드 작업: 파일 올리기 · 실행
    upload_job = view["case"] is None
    if upload_job and view["status"] not in ("done", "rejected"):
        with st.container(border=True):
            if view.get("fund_id"):
                st.caption(f"계약서 머리말에서 읽은 펀드 ID: {view['fund_id']}" + (" (읽지 못해 임시 이름 사용)" if view["fund_id"] == "UPLOAD" else ""))
            _upload_panel(view, busy)
    if upload_job and not view.get("has_run"):
        go, kw = _inputs_form("start_inputs", view, "실행")
        if go:
            ask("start", **kw)

    # ---------------------------------------------------- 2. 승인
    p = view.get("pending")
    if view["status"] == "awaiting_approval" and p and not view.get("fund_changed"):
        st.markdown("#### 2. 승인 — 조건표와 근거 원문")
        sc = p.get("review_scope") or {}
        if sc.get("label"):
            st.caption(show(sc["label"]))
        rows = []
        for f, entries in (p.get("timeline") or {}).items():
            for e in entries:
                rows.append({"조건": FIELD_KO.get(f, f), "값": field_value(f, e.get("value")), "적용 시작": e.get("from") or "",
                             "근거 문서": f"{e.get('doc')} {e.get('section') or ''}".strip(), "종류": kind_ko(e.get("kind")),
                             "원문 인용": e.get("quote")})
        st.dataframe(rows, hide_index=True, width="stretch")
        if p.get("notes"):
            with st.expander("적용 조건 결정 메모"):
                st.markdown("  \n".join(f"- {show(n)}" for n in p["notes"]))
        for e in p.get("excluded_documents") or []:
            st.warning(show(f"적용하지 않은 문서: {e.get('doc')} — {e.get('reason')}"))
        issues = p.get("issues") or []
        blockers = [i for i in issues if i.get("level") == "blocker"]
        for i in issues:
            (st.error if i.get("level") == "blocker" else st.warning)(show(("판단 보류: " if i.get("level") == "blocker" else "경고: ") + i["message"]))
        for e in p.get("errors") or []:
            st.error(show(f"이전 입력 오류(엔진이 받지 않음): {e}"))
        mfn = [i for i in blockers if i.get("concept") == "mfn"]
        if mfn and view.get("evidence_texts"):
            with st.expander("올린 MFN 근거 자료의 내용(원문 인용을 여기서 그대로 옮겨 적으세요)"):
                for name, text in view["evidence_texts"].items():
                    st.markdown(f"**{name}**")
                    st.code(text, language=None, wrap_lines=True)
        with st.form("decide"):
            approver = st.text_input("승인자 이름(본인 인증이 아님)", value="시연 승인자", disabled=busy)
            kind = st.radio("결정", ["승인", "보류(운용사 자료 요청)", "반려"], horizontal=True, disabled=busy)
            notes, mfn_in = {}, {}
            for i in blockers:
                if i.get("concept") == "mfn":
                    st.markdown(f"**MFN 판단** — {show(i['message'][:120])}")
                    if not view.get("evidence_files"):
                        st.caption("MFN 근거 자료가 아직 없습니다. 위 [파일 올리기]의 'MFN 근거 자료'에 먼저 올려 주세요.")
                    ex_ = st.radio("행사 여부", ["선택 안 함", "행사 안 함", "행사함"], horizontal=True, key=f"mfn_ex_{i['id']}", disabled=busy)
                    fl = st.selectbox("근거 파일(이 작업에 올린 파일만)", view.get("evidence_files") or ["(없음)"], key=f"mfn_f_{i['id']}", disabled=busy)
                    c1, c2 = st.columns(2)
                    pg = c1.text_input("쪽(숫자)", value="1", key=f"mfn_p_{i['id']}", disabled=busy)
                    sec = c2.text_input("조항(선택)", key=f"mfn_s_{i['id']}", disabled=busy)
                    qt = st.text_area("원문 인용(근거 파일의 문장 그대로)", key=f"mfn_q_{i['id']}", disabled=busy)
                    mfn_in[i["id"]] = (ex_, fl, pg, sec, qt)
                else:
                    notes[i["id"]] = st.text_input(f"판단 보류 해소 근거 — {i['message'][:60]}…", key=f"note_{i['id']}", disabled=busy)
            st.markdown("**조건 값 수정(선택)** — 원문과 다른 값으로 바꾸려면 사유와 확인이 필요합니다.")
            fields = ["(수정 안 함)"] + list(FIELD_KO)
            ef = st.selectbox("수정할 조건", fields, format_func=lambda f: FIELD_KO.get(f, f), disabled=busy)
            c1, c2 = st.columns(2)
            ev_ = c1.text_input("새 값(예: 1.75%, 365, 투자잔액 기준)", disabled=busy)
            efrom = c2.text_input("적용 시작일(선택, YYYY-MM-DD)", disabled=busy)
            ereason = st.text_input("수정 사유(근거)", disabled=busy)
            econf = st.checkbox("원문 근거의 값과 다르게 바꾸는 것을 확인함", disabled=busy)
            qs = st.text_area("보류 시 운용사에 물을 질문(한 줄에 하나)", disabled=busy)
            comment = st.text_input("메모(보류·반려 사유)", disabled=busy)
            ok = st.form_submit_button("결정 제출", disabled=busy)
        if ok:
            k = {"승인": "approve", "반려": "reject"}.get(kind, "hold")
            res = [{"issue_id": iid, "note": n} for iid, n in notes.items() if n.strip()]
            for iid, (ex_, fl, pg, sec, qt) in mfn_in.items():
                if ex_ != "선택 안 함":
                    res.append({"issue_id": iid, "mfn_exercised": "no" if ex_ == "행사 안 함" else "yes",
                                "evidence": {"file": fl, "page": pg, "section": sec, "quote": qt}})
            edits = []
            if ef != "(수정 안 함)":
                edits.append({"field": ef, "value": value_from_screen(ef, ev_), "from": efrom, "reason": ereason, "confirmed": econf})
            dec = {"decision": k, "approver": approver, "comment": comment, "resolutions": res, "edits": edits,
                   "questions": [x for x in qs.splitlines() if x.strip()]}
            ask("decide", run_id=view["run_id"], decision=dec)

    # ---------------------------------------------------- 3. 결과
    if view.get("quarters"):
        st.markdown("#### 3. 결과 — 분기별 청구액·재계산액·차이")
        st.info(f"**{core.DONE_LABEL}** — 조건표만 사람이 승인했고, 이 결과를 확정하는 결과 발행 승인은 하지 않았습니다. 질의서는 발송하지 않는 초안입니다.")
        sm = view.get("summary") or {}
        # 큰 숫자 칸(metric)은 화면이 좁으면 금액이 잘려 글자 줄로 보여 준다
        st.markdown(f"검사한 분기 **{sm.get('n_quarters_checked')}개** · 확인 필요 **{sm.get('n_issues')}건** · "
                    f"순 관리보수 청구 차이(기간 누계) **{money(sm.get('net_fee_overbilled_total'))}**")
        st.caption("청구 차이는 청구액 − 재계산액(재계산 기준액 차이)이며 손실액이 아닙니다. 합성 사례 결과입니다.")
        for q in view["quarters"]:
            st.markdown(f"**{q['period']}** " + ("— 확인 필요" if q["flag"] or q["integrity"] else "— 재계산과 일치"))
            st.dataframe([{"항목": r["label"], "청구액": money(r["billed"]), "재계산액": money(r["expected"]), "차이": money(r["diff"]),
                           "확인 필요": "예" if r["flag"] else ""} for r in q["rows"]], hide_index=True, width="stretch")
            dl = core.diagnosis_lines(q)
            if dl:
                st.caption("  \n".join(show(x) for x in dl))
            for x in q["integrity"]:
                st.caption("보고서 산식 점검: " + show(x))
        jb = sm.get("judgment_basis") or {}
        if jb:
            st.markdown("**판단 출처**: " + " · ".join(f"{k} {v}건" for k, v in jb.items()))
        t1, t2 = st.tabs(["내부 검토 메모(한국어)", "운용사 질의서 초안(영문, 발송 안 함)"])
        with t1:
            st.markdown(show(view.get("review_md")))
            st.download_button("내부 메모 내려받기", view.get("review_md") or "", file_name="review.md", disabled=busy)
        with t2:
            st.code(view.get("letter_md") or "", language=None, wrap_lines=True)
            st.download_button("질의서 초안 내려받기", view.get("letter_md") or "", file_name="letter_draft.md", disabled=busy)

    # ---------------------------------------------------- 자료 부족·보류·중단
    if view.get("has_run") and view["status"] in ("awaiting_documents", "needs_human", "stopped_input", "failed", "rejected"):
        st.markdown("#### " + ("펀드 ID가 바뀌었습니다 — 새 작업으로 시작해 주세요" if view.get("fund_changed")
                               else "자료가 바뀌었습니다 — 다시 검사해 주세요" if view.get("inputs_changed")
                               else "자료가 부족하거나 사람 확인이 필요합니다"))
        if view.get("stop_reason"):
            st.warning(show(view["stop_reason"]))
        for m in view.get("missing") or []:
            st.markdown(show(f"- 필요한 자료: **{m['period']} 분기 보고서** ({m['start']} ~ {m['end']})"))
        if view.get("data_request"):
            with st.expander("자료 요청서 초안(발송하지 않음)"):
                st.markdown(show(view["data_request"]))
                st.download_button("자료 요청서 내려받기", view["data_request"], file_name="data_request.md", disabled=busy)
        a, b = st.columns(2)
        if view.get("can_add_q4") and a.button("2026Q4 보고서 넣기(합성 자료)", key="add_q4", disabled=busy):
            ask("add_q4")
        if view.get("can_recheck") and b.button("자료 추가 후 다시 검사", key="recheck", disabled=busy):
            ask("recheck")

    # ---------------------------------------------------- 업로드 작업: 입력만 고쳐 새 작업으로
    if upload_job and view.get("has_run") and (view["status"] != "awaiting_approval" or view.get("fund_changed")):
        with st.expander("같은 파일로 새 작업 시작(투자자·의뢰 기간 고치기)",
                         expanded=view["status"] == "stopped_input" or bool(view.get("fund_changed"))):
            st.caption("올린 파일을 다시 올리지 않고 새 작업으로 처음부터 실행합니다. 지금 작업의 승인 기록은 이어받지 않습니다.")
            go, kw = _inputs_form("restart_inputs", view, "같은 파일로 새 작업 시작")
            if go:
                ask("restart_inputs", **kw)

    st.divider()
    if st.button("내 작업 지우기", key="delete", disabled=busy):
        try:
            core.delete_space(BASE, S.sid)
            _restart()
            S.msg = "작업 공간과 실행 자료를 지웠습니다."
        except core.WebError as e:
            S.err = str(e)
        st.rerun()

if S.pending:                       # 화면을 잠근 채 그린 뒤 실행 → 끝나면 결과를 작업 폴더에서 다시 읽어 그린다
    with st.spinner("실행 중…"):
        _execute(S.pending)
    st.rerun()
