"""FeeGuard 웹 화면 (Streamlit) — 화면만 담당한다. 계산·판독·승인은 feeguard.runner, 그 앞뒤 처리는 webapp/core.py.

실행:  streamlit run webapp/app.py
· 버튼을 누르면 '할 일'을 세션에 넣고 화면을 다시 그린다 → 실행하는 동안 모든 버튼·입력칸을 잠근 채 그린 뒤 맨 끝에서 실행한다.
· 결과는 작업 폴더에서 매번 다시 읽는다(core.load_view). 작업 ID는 화면에 글자로 보여 주지 않는다.
· 금액(천 단위 쉼표)·비율(%)은 보여 줄 때만 바꾼다. 저장된 값은 그대로.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:                     # `streamlit run webapp/app.py`로 켜도 feeguard·webapp을 찾게
    sys.path.insert(0, str(ROOT))

import streamlit as st                            # noqa: E402

from feeguard.terms import FIELD_KO              # noqa: E402
from webapp import core                           # noqa: E402
from webapp.display import field_value, money, show   # noqa: E402

BASE = core.DEFAULT_BASE
st.set_page_config(page_title="FeeGuard 보수 검증 — 웹 시연", layout="wide")


@st.cache_resource(show_spinner="합성 시연 자료를 준비하는 중…")
def _seed():
    return core.seed_funds(BASE)


# ============================================================ 세션과 요청
S = st.session_state
for k, v in (("sid", None), ("jid", None), ("pending", None), ("msg", None), ("err", None), ("gone", False)):
    S.setdefault(k, v)


def ask(action: str, **kw):
    """버튼 → 할 일 등록(1회용 번호 포함) → 다시 그리기. 실제 실행은 화면을 잠근 채 맨 끝에서 한다."""
    if S.pending:
        return
    S.pending = {"action": action, "kw": kw, "token": core.new_token()}
    S.msg = S.err = None
    st.rerun()


def _execute(p: dict):
    try:
        if p["action"] == "new_case":
            if S.sid:
                try:
                    core.space_dir(BASE, S.sid)
                except core.SpaceGone:
                    S.sid = None
            if not S.sid:
                S.sid = core.new_space(BASE)               # 방문자 공간은 첫 실행 때 만든다
            S.jid = core.new_job(BASE, S.sid, p["kw"]["case"])
            r = core.run_action(BASE, S.sid, S.jid, p["token"], "start")
        else:
            r = core.run_action(BASE, S.sid, S.jid, p["token"], p["action"], **p["kw"])
        S.msg = r["message"]
        S.gone = False
    except core.SpaceGone as e:
        S.gone, S.err, S.jid = True, str(e), None
    except core.WebError as e:
        S.err = str(e)
    finally:
        S.pending = None


def _restart():
    S.sid = S.jid = S.msg = S.err = None
    S.gone = False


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
if S.msg:                           # 초록색은 완료일 때만. 승인 대기·안내는 파란색, 자료 대기·보류·중단·반려는 노란색
    box = (st.success if S.msg.startswith("완료") else
           st.info if S.msg.startswith(("승인 대기", "2026Q4", "작업 공간과", "같은 요청")) else st.warning)
    box(show(S.msg))
if S.pending:
    st.info("실행 중입니다. 끝날 때까지 버튼과 입력칸이 잠깁니다…")

# ------------------------------------------------------------ 1. 입력: 준비된 사례
with st.expander("1. 입력 — 준비된 합성 사례 고르기", expanded=view is None):
    st.caption("시연 순서: 장면 1 → 장면 2 → 장면 3. 각 사례는 고정된 투자자·의뢰 기간으로 실행합니다. 누를 때마다 새 작업으로 처음부터 시작합니다.")
    for key in core.CASE_ORDER:
        c = core.CASES[key]
        a, b = st.columns([4, 1])
        a.markdown(f"**{c['title']}**  \n{c['about']}  \n<small>" + show(f"펀드 {c['fund']} · 투자자 {c['investor']} · 의뢰 기간 "
                                                                         f"{c['period'][0]} ~ {c['period'][1]}") + "</small>",
                   unsafe_allow_html=True)
        if b.button("이 사례로 새로 시작", key=f"start_{key}", disabled=busy):
            ask("new_case", case=key)

if view is None:
    if S.pending:
        _execute(S.pending)
        st.rerun()
    st.stop()

# ------------------------------------------------------------ 2단: 왼쪽 작업 로그 / 오른쪽 단계별 화면
left, right = st.columns([2, 3], gap="large")
with left:
    st.markdown("#### 작업 로그")
    st.caption("단계가 끝난 뒤 한 번에 표시합니다(실시간 중계 아님).")
    lv = {"✓": "✅", "✗": "⛔", "!": "⚠️"}
    for e in view.get("events") or []:
        st.markdown(f"{lv.get(e.get('level'), '•')} `{e.get('t')}` **{e.get('stage')}** · {e.get('tool')}  \n{show(e.get('msg'))}")

with right:
    st.markdown(f"#### {view['case_title']}")
    if view.get("case_about"):
        st.caption(view["case_about"])
    st.markdown(f"상태: **{view['status_label']}**")
    if view.get("period"):
        st.caption(show(f"펀드 {view.get('fund_id')} · 투자자 {view.get('investor')} · 의뢰 기간 {view['period'][0]} ~ {view['period'][1]}"))
    ex = view.get("explain")
    if ex:
        with st.container(border=True):
            st.markdown("**적용한 근거**  \n" + "  \n".join(f"- {show(b)}" for b in ex["basis"]))
            st.markdown(f"**판정 이유**  \n{show(ex['reason'])}")
            st.markdown(f"**다음에 필요한 조치**  \n{show(ex['next'])}")
    elif not view.get("has_run"):
        st.info(view["next_step"])

    # ---------------------------------------------------- 3. 승인
    p = view.get("pending")
    if view["status"] == "awaiting_approval" and p:
        st.markdown("#### 2. 승인 — 조건표와 근거 원문")
        sc = p.get("review_scope") or {}
        if sc.get("label"):
            st.caption(show(sc["label"]))
        rows = []
        for f, entries in (p.get("timeline") or {}).items():
            for e in entries:
                rows.append({"조건": FIELD_KO.get(f, f), "값": field_value(f, e.get("value")), "적용 시작": e.get("from") or "",
                             "근거 문서": f"{e.get('doc')} {e.get('section')}", "종류": e.get("kind"), "원문 인용": e.get("quote")})
        st.dataframe(rows, hide_index=True, width="stretch")
        if p.get("notes"):
            with st.expander("적용 조건 결정 메모"):
                st.markdown("  \n".join(f"- {show(n)}" for n in p["notes"]))
        for e in p.get("excluded_documents") or []:
            st.warning(show(f"적용하지 않은 문서: {e.get('doc')} — {e.get('reason')}"))
        blockers = [i for i in p.get("issues") or [] if i.get("level") == "blocker"]
        for i in p.get("issues") or []:
            (st.error if i.get("level") == "blocker" else st.warning)(show(("판단 보류: " if i.get("level") == "blocker" else "경고: ") + i["message"]))
        for e in p.get("errors") or []:
            st.error(show(f"이전 입력 오류: {e}"))
        with st.form("decide"):
            approver = st.text_input("승인자 이름(본인 인증이 아님)", value="시연 승인자", disabled=busy)
            kind = st.radio("결정", ["승인", "보류(운용사 자료 요청)", "반려"], horizontal=True, disabled=busy)
            notes = {}
            for i in blockers:
                if i.get("concept") != "mfn":
                    notes[i["id"]] = st.text_input(f"판단 보류 해소 근거 — {i['message'][:60]}…", key=f"note_{i['id']}", disabled=busy)
            comment = st.text_input("메모(보류·반려 사유)", disabled=busy)
            ok = st.form_submit_button("결정 제출", disabled=busy)
        if ok:
            k = {"승인": "approve", "반려": "reject"}.get(kind, "hold")
            dec = {"decision": k, "approver": approver, "comment": comment,
                   "resolutions": [{"issue_id": iid, "note": n} for iid, n in notes.items() if n.strip()]}
            ask("decide", run_id=view["run_id"], decision=dec)

    # ---------------------------------------------------- 4. 결과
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
        st.markdown("#### 자료가 부족하거나 사람 확인이 필요합니다")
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
