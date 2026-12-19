"""FeeGuard 웹 화면 (Streamlit) — 화면만 담당한다. 계산·판독·승인은 feeguard.runner, 그 앞뒤 처리는 webapp/core.py.

실행:  streamlit run webapp/app.py
· 버튼을 누르면 '할 일'을 세션에 넣고 화면을 다시 그린다 → 실행하는 동안 모든 버튼·입력칸을 잠근 채 그린 뒤 맨 끝에서 실행한다.
· 결과는 작업 폴더에서 매번 다시 읽는다(core.load_view). 작업 ID는 화면에 글자로 보여 주지 않는다.
· 금액(천 단위 쉼표)·비율(%)·조건표의 영어 값(한국어 이름)은 보여 줄 때만 바꾼다. 저장된 값은 그대로.
"""
from __future__ import annotations

import os
import re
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
from webapp import core, plain                    # noqa: E402
from webapp.display import field_value, kind_ko, money, show, value_from_screen   # noqa: E402

BASE = core.DEFAULT_BASE
st.set_page_config(page_title="FeeGuard 보수 검증 — 웹 시연", layout="wide")


@st.cache_resource(show_spinner="합성 시연 자료를 준비하는 중…")
def _seed():
    return core.seed_funds(BASE)


# ============================================================ 세션과 요청
RULES_OPT, CLAUDE_OPT = "규칙 판독(API 호출 없음)", "Claude로 읽기(실제 호출)"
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


def _progress():
    """W: Claude로 읽기 진행 칸. 첫 알림이 올 때 만든다(규칙 판독에서는 알림이 없어 화면에 아무것도 생기지 않음)."""
    box = {}

    def cb(msg):
        if "s" not in box:
            box["s"] = st.status("Claude로 읽는 중…", expanded=True)
        easy = plain.say(msg)                          # P: 쉬운 말(진행 칸은 이미 펼침 칸이라 원래 문장은 캡션으로)
        box["s"].write(show(easy))
        if easy != msg:
            box["s"].caption("원래 문장: " + show(msg))
    return cb, box


def _orig(lines, what):
    """P: 쉬운 말로 바꿔 보여 준 줄들의 원래 문장(엔진 원문)을 '원래 문장 보기' 펼침 칸 하나에 순서대로 모은다.
    펼침 칸 안에서는 부르지 않는다(Streamlit은 펼침 칸 안에 펼침 칸을 넣을 수 없음) — 그곳은 _orig_caption."""
    lines = [str(x) for x in lines if x is not None and str(x).strip()]
    if lines:
        with st.expander(f"원래 문장 보기 — {what}({len(lines)}줄)"):
            st.markdown("  \n".join(show(x) for x in lines))


def _orig_caption(lines):
    """P: 이미 펼침 칸 안인 곳의 원래 문장(새 펼침 칸 없이 캡션 하나)."""
    lines = [str(x) for x in lines if x is not None and str(x).strip()]
    if lines:
        st.caption("원래 문장: " + "  \n".join(show(x) for x in lines))


def _execute(p: dict):
    cb, box = _progress()
    try:
        a, kw = p["action"], p["kw"]
        if a == "new_case":
            _ensure_space()
            S.jid = core.new_job(BASE, S.sid, kw["case"], reader=kw.get("reader", "rules"))
            r = core.run_action(BASE, S.sid, S.jid, p["token"], "start", progress=cb)
        elif a == "new_upload":
            _ensure_space()
            S.jid = core.new_job(BASE, S.sid, None, reader=kw.get("reader", "rules"))
            r = {"message": "새 업로드 작업을 만들었습니다. 계약 문서와 분기 보고서를 올린 뒤 [실행]을 누르세요."}
        elif a == "restart_inputs":                # 파일은 다시 올리지 않고 투자자·의뢰 기간만 고쳐 새 작업으로
            S.jid = core.new_job_from(BASE, S.sid, S.jid)
            r = core.run_action(BASE, S.sid, S.jid, p["token"], "start", progress=cb, **kw)
        elif a == "retry":                         # W: 규칙 판독으로 다시 실행 / Claude로 다시 시도 → 새 작업
            S.jid, skw = core.retry_job(BASE, S.sid, S.jid, kw["reader"])
            r = core.run_action(BASE, S.sid, S.jid, p["token"], "start", progress=cb, **skw)
        else:
            r = core.run_action(BASE, S.sid, S.jid, p["token"], a, progress=cb, **kw)
        if "s" in box:
            box["s"].update(label="Claude 판독 단계 끝", state="complete")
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


# 승인 조건표 열 너비(픽셀). 화면 폭 약 1,200픽셀에서 표 폭이 약 480픽셀이라, 그 안에 '종류'까지 잘리지 않게 앞 열을 맞추고
# 긴 '원문 인용'은 옆으로 밀어 본다(표 내용·열 순서는 그대로)
COND_COLS = {"조건": st.column_config.TextColumn(width=140), "값": st.column_config.TextColumn(width=95),
             "적용 시작": st.column_config.TextColumn(width=65), "근거 문서": st.column_config.TextColumn(width=78),
             "종류": st.column_config.TextColumn(width=85), "원문 인용": st.column_config.TextColumn(width="large")}


def _smaller_headings(md: str) -> str:
    """저장된 메모의 제목(#·##·###)을 화면에서만 세 단계 작게(#### 이하) — 펼침 칸 안 제목이 페이지 제목보다 커지지 않게. 파일은 그대로."""
    return re.sub(r"^(#{1,6})(?=\s)", lambda m: "#" * min(6, len(m.group(1)) + 3), md or "", flags=re.M)


def _retry_buttons(busy):
    """W: [규칙 판독으로 다시 실행] [Claude로 다시 시도] — 둘 다 같은 사례(같은 파일)로 새 작업을 만든다."""
    a, b = st.columns(2)
    if a.button("규칙 판독으로 다시 실행", key="retry_rules", disabled=busy):
        ask("retry", reader="rules")
    if b.button(f"Claude로 다시 시도(이 방문 남은 {CS['session_left']}회)", key="retry_claude", disabled=busy or not CS["ok"]):
        ask("retry", reader="claude")
    if not CS["ok"]:
        st.caption(show(plain.say(CS["reason"])))


def _crosscheck_panel(view):
    """W: 부속문서마다 규칙 판독 ↔ Claude 판독 대조 결과(같음·다름·받지 않음·참고용 값·오류).
    P: 쉬운 문장으로 보여 주고, 원래 문장은 칸 아래 '원래 문장 보기' 펼침 칸 하나에 모은다."""
    st.markdown("**부속문서 맞춰 보기(규칙이 읽은 값 ↔ Claude가 읽은 값)** — 같을 때만 진행합니다. 참고용 값은 확정이 아니며 자동으로 넣지 않습니다.")
    origs = []
    for c in view.get("crosschecks") or []:
        pairs = plain.crosscheck_lines(c)
        (st.info if c["status"] == "agree" else st.warning)(show("  \n".join(e for e, _ in pairs)))
        origs += [o for _, o in pairs]
    _orig(origs, "부속문서 맞춰 보기")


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
CS = core.claude_status(BASE, S.sid)                # W: Claude로 읽기를 쓸 수 있는지·이유·남은 횟수(키 값은 보지 않음)
if not CS["ok"] and S.get("reader_choice") == CLAUDE_OPT:
    S.reader_choice = RULES_OPT
use_claude = (view.get("reader") == "claude") if view else (S.get("reader_choice") == CLAUDE_OPT)

st.markdown("### FeeGuard 사모펀드 보수 검증 — 웹 시연")
st.markdown("운용사가 보낸 보수 청구서가 **계약서대로 맞게 계산됐는지** 다시 계산해 보고, 틀린 곳과 그 이유를 찾아 주는 AI 에이전트입니다.")
if use_claude:
    st.warning("**연습용 가짜(합성) 자료로 돌아가는 시연 화면**입니다. 실제 계약서나 개인정보는 올리지 마세요. 결과와 질의서는 **초안**이며 아무 데도 보내지 않습니다.  \n"
               f"지금 계약서는 **Claude로 읽기**입니다: AI(Claude, {CS['model_label']})가 계약서를 읽고, 프로그램이 그 내용이 계약서 원문에 정말 "
               "있는지 한 번 더 맞춰 봅니다. 돈 계산은 AI가 아니라 프로그램이 하고, 사람이 조건을 승인하기 전에는 계산하지 않습니다.")
else:
    st.warning("**연습용 가짜(합성) 자료로 돌아가는 시연 화면**입니다. 실제 계약서나 개인정보는 올리지 마세요. 결과와 질의서는 **초안**이며 아무 데도 보내지 않습니다.  \n"
               "계약 판독은 **규칙 판독**입니다(Claude API를 부르지 않음): 미리 만든 규칙으로 계약서를 읽습니다. "
               "돈 계산은 프로그램이 하고, 사람이 조건을 승인하기 전에는 계산하지 않습니다.")

with st.expander("처음이신가요? — 3단계 사용법과 용어 풀이", expanded=view is None and not S.pending):
    st.markdown("**사용법**  \n"
                "1. 아래 **1. 시작**에서 사례 하나를 골라 [새로 시작]을 누릅니다. 처음이라면 '시연 장면'을 위에서부터, 또는 '합성 펀드 16개 전체'에서 F07을 추천합니다.  \n"
                "2. 프로그램이 계약서에서 읽은 보수 조건표가 나옵니다. 표를 훑어보고 '승인'을 고른 뒤 **[결정 제출]**을 누릅니다.  \n"
                "3. **3. 결과**의 '한눈에 보기'에서 운용사가 얼마를 더(덜) 청구했는지, 왜 그런지 쉬운 말로 확인합니다. 숫자 표와 계약서 원문은 '자세히' 칸을 열면 보입니다.")
    st.markdown("**용어 풀이**  \n" + "  \n".join(f"- **{w}**: {m}" for w, m in plain.GLOSSARY))

if S.gone:
    st.info(S.err or core.GONE_MESSAGE)
    if st.button("다시 시작", key="restart", disabled=busy):
        _restart()
        st.rerun()
_top_orig = []                      # P: 맨 위 안내 줄의 원래 문장(바꿨을 때만)
if S.err and not S.gone:
    st.error(show(plain.say(S.err)))
    if plain.say(S.err) != S.err:
        _top_orig.append(S.err)
if S.msg:                           # 초록색은 완료일 때만. 자료 대기·보류·중단·반려는 노란색, 그 밖의 안내는 파란색
    box = (st.success if S.msg.startswith("완료") else
           st.warning if S.msg.startswith(("자료 대기", "상태:", "반려")) or "펀드 ID가" in S.msg else st.info)
    msg = plain.say(S.msg)
    if S.msg.startswith("완료"):                   # 엔진의 완료 문구(상태 이름 나열)를 쉬운 말로. 원래 상태 이름은 결과의 '자세히' 칸에 그대로
        msg = "완료 — 검사가 끝났습니다. 아래 '3. 결과'에서 확인하세요(결과와 질의서는 초안)."
    elif msg != S.msg:
        _top_orig.append(S.msg)
    box(show(msg))
_orig(_top_orig, "맨 위 안내")
if S.pending:
    st.info("실행 중입니다. 끝날 때까지 버튼과 입력칸이 잠깁니다…")

# ------------------------------------------------------------ 1. 입력
with st.expander("1. 시작 — 사례를 고르거나 내 문서 올리기", expanded=view is None):
    off = not CS["ok"]                                  # Claude를 쓸 수 없으면 선택 칸 전체가 잠긴다(라디오는 한 항목만 끌 수 없음)
    st.caption("먼저 계약서를 누가 읽을지 고르세요. **규칙 판독**은 미리 만든 규칙으로 읽습니다(무료·빠름, 익숙한 문장형 계약서만 읽음). "
               "**Claude로 읽기**는 AI가 직접 읽습니다(처음 보는 표 형식 계약서도 읽음, 실제 AI 호출이라 횟수 제한이 있음).")
    choice = st.radio("읽기 방식", [RULES_OPT, CLAUDE_OPT], key="reader_choice", horizontal=True, disabled=busy or off,
                      format_func=lambda o: f"{o} — 사용 중" if off and o == RULES_OPT else (f"{o} — 꺼짐" if off else o))
    if off:                                             # 잠긴 칸이 회색이라 규칙 판독까지 꺼진 것처럼 보이지 않게 진한 글씨로 한 줄
        st.markdown("지금 읽기 방식: **규칙 판독**(사용 가능, API 호출 없음) · Claude로 읽기만 꺼져 있습니다.")
    if CS["ok"]:
        st.caption(f"Claude로 읽기: 모델 {CS['model_label']} · 이 방문에서 남은 횟수 {CS['session_left']}/{CS['session_max']}회 · "
                   f"서버 전체 오늘 남은 횟수 {CS['day_runs_left']}/{CS['day_runs_max']}회. 한 번에 보통 10~20초 걸리고, 읽는 동안 진행 상황을 보여 줍니다. "
                   "본계약은 Claude가 읽고, 부속문서(변경계약·사이드레터·통지)는 규칙과 Claude가 각각 읽어 서로 맞춰 봅니다. 계산은 승인 뒤 프로그램이 합니다.")
    else:
        st.caption(show(plain.say(CS["reason"])))
    reader ="claude" if (choice == CLAUDE_OPT and CS["ok"]) else "rules"
    t_case, t_all, t_up = st.tabs(["시연 장면(추천 순서)", "합성 펀드 16개 전체", "내 문서 올리기(합성 자료만)"])
    with t_all:
        st.caption("시험용으로 만든 가짜 펀드 16개입니다. 펀드마다 일부러 심어 둔 실수가 있고(정답을 알고 있음), 프로그램이 그것을 찾아내는지 볼 수 있습니다. "
                   f"모두 투자자 {core.LP_NAME}, 검토 기간 2026-01-01 ~ 2026-12-31로 실행합니다.")
        fid = st.selectbox("펀드 고르기", core.FUND_IDS, index=core.FUND_IDS.index("F07"), key="fund_pick", disabled=busy,
                           format_func=lambda f: f"{f} · {plain.FUNDS[f]['docs']} · 심어 둔 문제: {plain.FUNDS[f]['planted'][:40]}"
                                                 + ("…" if len(plain.FUNDS[f]['planted']) > 40 else ""))
        fi = plain.FUNDS[fid]
        st.markdown(f"**{plain.fund_title(fid)}**  \n- 들어 있는 문서: {fi['docs']}  \n- 일부러 심어 둔 문제: {fi['planted']}  \n"
                    f"- 예상 결과(규칙 판독 기준): {show(fi['expect'])}")
        if st.button(f"{fid}로 새로 시작", key="start_fund", disabled=busy):
            ask("new_case", case=f"fund_{fid}", reader=reader)
    with t_case:
        st.caption("발표 시연 순서: 장면 1 → 장면 2 → 장면 3 → F07 → F13. 각 사례는 정해진 투자자·검토 기간으로 실행하며, 누를 때마다 처음부터 새로 시작합니다.")
        for key in core.CASE_ORDER:
            c = core.CASES[key]
            a, b = st.columns([4, 1])
            a.markdown(f"**{c['title']}**  \n{c['about']}  \n<small>" + show(f"펀드 {c['fund']} · 투자자 {c['investor']} · 의뢰 기간 "
                                                                             f"{c['period'][0]} ~ {c['period'][1]}") + "</small>",
                       unsafe_allow_html=True)
            if b.button("이 사례로 새로 시작", key=f"start_{key}", disabled=busy):
                ask("new_case", case=key, reader=reader)
    with t_up:
        st.caption("실제 계약서나 개인정보는 올리지 마세요. 합성 펀드 16개 중 하나의 문서 묶음(ZIP)을 내려받아 압축을 풀고, "
                   "계약 문서·분기 보고서를 각각 올려 볼 수 있습니다. "
                   f"예시의 투자자 이름: {core.LP_NAME} · 검토 기간 2026-01-01 ~ 2026-12-31")
        ex = st.selectbox("내려받을 예시 펀드", core.FUND_IDS, index=core.FUND_IDS.index("F07"), key="example_pick", disabled=busy,
                          format_func=lambda f: (core.EXAMPLES[f] if f in core.EXAMPLES else f"{f} 묶음(계약 문서·분기 보고서) · {plain.FUNDS[f]['docs']}"))
        st.download_button(f"{ex} 예시 내려받기(ZIP)", core.example_zip(BASE, ex), file_name=f"feeguard_example_{ex}.zip",
                           mime="application/zip", key="example_dl", disabled=busy)
        if st.button("업로드한 문서로 새 작업", key="new_upload", disabled=busy):
            ask("new_upload", reader=reader)

with st.expander("저장된 실제 호출 결과 — Claude가 합성 펀드 16개 계약서를 실제로 읽어 본 성적표(2026-12-18, Opus 5.5·Sonnet 5.5 각 1회)"):
    SL = core.saved_live()
    st.caption("미리 저장된 실제 호출 결과입니다(지금 이 화면에서 새로 호출한 결과가 아님). AI가 읽은 값이 정답과 몇 개 맞았는지, 틀렸을 때 잘못 끝내지 않고 "
               "멈췄는지를 보여 줍니다. 이때 조건 승인은 사람이 아니라 시험용 스크립트가 했습니다. 가짜(합성) 자료 기준이라 실제 계약서에서의 정확도나 "
               "절약되는 시간을 뜻하지는 않습니다. 비용은 단가로 계산한 추정값입니다.")
    st.markdown(SL["metrics_md"].replace("~", "\\~") or "기록 파일을 찾지 못했습니다.")
    st.markdown("**F13 장면(Opus 5.5)**  \n" + SL["f13_md"].replace("~", "\\~"))
    s1, s2 = st.tabs(["F13 내부 검토 메모(한국어)", "F13 운용사 질의서 초안(영문, 발송 안 함)"])
    with s1:
        st.markdown(_smaller_headings(SL["review_md"]).replace("~", "\\~"))
    with s2:
        st.code(SL["letter_md"], language=None, wrap_lines=True)

if view is None:
    if S.pending:
        _execute(S.pending)
        st.rerun()
    st.stop()

# ------------------------------------------------------------ 2단: 왼쪽 작업 로그 / 오른쪽 단계별 화면
left, right = st.columns([2, 3], gap="large")
with left:
    st.markdown("#### 에이전트가 한 일(작업 기록)")
    st.caption("에이전트가 어떤 순서로 무엇을 했는지 보여 줍니다: 계획 → 자료 읽기 → 계약 조건 뽑기 → 원문과 맞춰 보기 → 사람 승인 → 계산 → "
               "청구액과 비교 → 원인 찾기 → 보고서 작성. ✅ 확인됨 · ⚠️ 차이·주의 · ⛔ 멈춤. 단계가 끝난 뒤 한 번에 표시하며, 지난 검사 기록도 남겨 둡니다.")
    lv = {"✓": "✅", "✗": "⛔", "!": "⚠️"}
    evs = view.get("events") or []
    for e in evs:                                       # P: 도구 이름·문장은 쉬운 말로, 원래 문장은 아래 펼침 칸 하나에
        st.markdown(f"{lv.get(e.get('level'), '•')} `{e.get('t')}` **{plain.stage_ko(e.get('stage'))}** "
                    f"· {plain.tool_ko(e.get('tool'))}  \n{show(plain.say(e.get('msg')))}")   # 올린 문서 글자가 섞일 수 있어 HTML은 쓰지 않는다
    if evs:
        with st.expander(f"원래 문장 보기 — 작업 기록 전체({len(evs)}줄, 프로그램이 남긴 문장 그대로)"):
            st.markdown("  \n".join(f"`{e.get('t')}` {e.get('tool')} · " + show(e.get("msg")) for e in evs))

with right:
    st.markdown(f"#### {view['case_title']}")
    if view.get("case_about"):
        st.caption(view["case_about"])
    if view.get("period"):
        st.caption(show(f"펀드 {view.get('fund_id') or '(계약서에서 읽는 중)'} · 투자자 {view.get('investor')} · "
                        f"검토 기간 {view['period'][0]} ~ {view['period'][1]}"))
    ex = view.get("explain")
    if view.get("has_run"):                             # 지금 상태를 쉬운 말 한 줄로(자세한 판정은 아래 펼침 칸)
        color, line = plain.status_line(view)
        getattr(st, color)(line)
    if ex:
        with st.expander(f"자세히: 상태 표시와 판단 근거 — 상태: {view['status_label']}"):
            st.markdown(f"상태: **{view['status_label']}**")
            st.markdown("**적용한 근거**  \n" + "  \n".join(f"- {show(plain.say(b))}" for b in ex["basis"]))
            st.markdown(f"**판정 이유**  \n{show(plain.say(ex['reason']))}")
            st.markdown(f"**다음에 필요한 조치**  \n{show(plain.say(ex['next']))}")
            _orig_caption([x for x in list(ex["basis"]) + [ex["reason"], ex["next"]] if plain.say(x) != x])   # 이미 펼침 칸 안 → 캡션
    elif not view.get("has_run"):
        st.info("계약 문서와 분기 보고서를 올리고 투자자·의뢰 기간을 넣은 뒤 [실행]을 누르세요." if view["case"] is None else plain.say(view["next_step"]))
    if view["status"] == "claude_hold":                 # W: Claude 판독 보류 — 규칙 결과로 바꾸지 않고 사람이 고른다
        hb = f"Claude 판독 보류 — {view['claude_hold']}. 계산하지 않았고, 규칙 판독 결과로 자동으로 바꾸지 않았습니다."
        st.warning(show(plain.say(hb)))
        _orig([hb] if plain.say(hb) != hb else [], "Claude 판독 보류")
        _retry_buttons(busy)

    # ---------------------------------------------------- 업로드 작업: 파일 올리기 · 실행
    upload_job = view["case"] is None
    if upload_job and view["status"] not in ("done", "rejected", "claude_hold"):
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
        st.markdown("#### 2. 사람 확인(승인) — 프로그램이 계약서에서 읽은 보수 조건")
        st.caption("표의 한 줄이 조건 하나입니다. '값'이 오른쪽 '원문 인용'(계약서 문장 그대로)과 맞는지 보고, 맞으면 아래에서 '승인'을 고른 뒤 "
                   "[결정 제출]을 누르세요. 표가 넓으면 옆으로 밀어 볼 수 있습니다. 빨간 '판단 보류'가 있으면 프로그램이 스스로 정하지 못한 부분이라 "
                   "근거를 적거나 '보류'를 골라 운용사에 자료를 요청합니다.")
        sc = p.get("review_scope") or {}
        if sc.get("label"):
            easy = plain.say(sc["label"])                # 바꾼 문장은 '검토 범위 …'로 시작한다
            st.caption(show(easy if easy != sc["label"] else "검토 범위: " + sc["label"]))
            if easy != sc["label"]:
                st.caption("원래 문장: " + show("검토 범위: " + sc["label"]))
        rows = []
        for f, entries in (p.get("timeline") or {}).items():
            for e in entries:
                rows.append({"조건": FIELD_KO.get(f, f), "값": field_value(f, e.get("value")), "적용 시작": e.get("from") or "",
                             "근거 문서": f"{e.get('doc')} {e.get('section') or ''}".strip(), "종류": kind_ko(e.get("kind")),
                             "원문 인용": e.get("quote")})
        rr = view.get("reader_rows") or []
        if view.get("reader") == "claude" and len(rr) == len(rows):      # W: Claude 작업에만 '읽은 주체'·'원문 대조' 열
            for row, r in zip(rows, rr):
                row["읽은 주체"], row["원문 대조"] = plain.say(r["who"]), plain.say(r["check"])   # P: 표 칸도 쉬운 말(틀에 없으면 그대로)
        st.dataframe(rows, hide_index=True, width="stretch", column_config=COND_COLS)   # 열 너비만 정함(표 내용·순서는 그대로)
        if view.get("reader") == "claude":
            st.caption(show(f"읽기 방식: Claude({view.get('claude_model')})로 읽기 · 이번 실행의 Claude 호출 {view.get('claude_calls') or 0}회. "
                            "조건표에는 프로그램이 계약서 원문과 맞춰 본 값(옮겨 적은 문장이 계약서·그 조항에 있는지, 문장 속 숫자가 값과 같은지)만 들어갑니다."))
            dropped = [e for e in view.get("events") or [] if e.get("stage") == "verify" and "폐기" in str(e.get("msg"))]
            if dropped:
                with st.expander(f"원문과 맞지 않아 버린 값 {len(dropped)}건"):
                    st.markdown("  \n".join(f"- {show(plain.say(e.get('msg')))}" for e in dropped))
                    _orig_caption([e.get("msg") for e in dropped])            # 이미 펼침 칸 안 → 캡션
            if view.get("crosschecks"):
                _crosscheck_panel(view)
            if view.get("crosscheck_error"):
                st.warning("부속문서의 Claude 판독을 받지 못했습니다(호출 실패·시간 초과·상한). 이 보류는 메모나 승인으로 풀 수 없습니다.")
                _retry_buttons(busy)
        if p.get("notes"):
            with st.expander("적용 조건 결정 메모"):
                st.markdown("  \n".join(f"- {show(plain.say(n))}" for n in p["notes"]))
                _orig_caption([n for n in p["notes"] if plain.say(n) != n])   # 이미 펼침 칸 안 → 캡션
        # P: 적용하지 않은 문서·판단 보류·경고·지난번 입력 오류는 쉬운 말로, 원래 문장은 아래 펼침 칸 하나에
        hold_orig = []
        for e in p.get("excluded_documents") or []:
            raw = f"적용하지 않은 문서: {e.get('doc')} — {e.get('reason')}"
            st.warning(show(plain.say(raw)))
            hold_orig.append(raw)
        issues = p.get("issues") or []
        blockers = [i for i in issues if i.get("level") == "blocker"]
        for i in issues:
            raw = ("판단 보류: " if i.get("level") == "blocker" else "경고: ") + i["message"]
            (st.error if i.get("level") == "blocker" else st.warning)(show(plain.say(raw)))
            hold_orig.append(raw)
        for e in p.get("errors") or []:
            raw = f"이전 입력 오류(엔진이 받지 않음): {e}"
            st.error(show(plain.say(raw)))
            hold_orig.append(raw)
        _orig(hold_orig, "적용하지 않은 문서·판단 보류·입력 오류")
        mfn = [i for i in blockers if i.get("concept") == "mfn"]
        if mfn and view.get("evidence_texts"):
            with st.expander("올린 권리 행사 확인 자료의 내용(계약서 문장을 여기서 그대로 옮겨 적으세요)"):
                for name, text in view["evidence_texts"].items():
                    st.markdown(f"**{name}**")
                    st.code(text, language=None, wrap_lines=True)
        with st.form("decide"):
            approver = st.text_input("승인자 이름(본인 인증이 아님)", value="시연 승인자", disabled=busy)
            kind = st.radio("결정", ["승인", "보류(운용사 자료 요청)", "반려"], horizontal=True, disabled=busy)
            notes, mfn_in = {}, {}
            for k_i, i in enumerate(blockers):
                if i.get("concept") == "mfn":
                    st.markdown(f"**'다른 투자자의 더 좋은 조건을 고를 권리'를 썼는지 판단** — {show(plain.say(i['message'])[:120])}")
                    if not view.get("evidence_files"):     # 'MFN 근거 자료'는 위 파일 올리기 칸의 이름(그대로)
                        st.caption("권리를 썼는지 보여 주는 확인 자료가 아직 없습니다. 위 [파일 올리기]의 「MFN 근거 자료」 칸에 먼저 올려 주세요.")
                    ex_ = st.radio("행사 여부", ["선택 안 함", "행사 안 함", "행사함"], horizontal=True, key=f"mfn_ex_{i['id']}", disabled=busy)
                    fl = st.selectbox("근거 파일(이 작업에 올린 파일만)", view.get("evidence_files") or ["(없음)"], key=f"mfn_f_{i['id']}", disabled=busy)
                    c1, c2 = st.columns(2)
                    pg = c1.text_input("쪽(숫자)", value="1", key=f"mfn_p_{i['id']}", disabled=busy)
                    sec = c2.text_input("조항(선택)", key=f"mfn_s_{i['id']}", disabled=busy)
                    qt = st.text_area("원문 인용(근거 파일의 문장 그대로)", key=f"mfn_q_{i['id']}", disabled=busy)
                    mfn_in[i["id"]] = (ex_, fl, pg, sec, qt)
                else:
                    # 같은 번호의 판단 보류가 여러 개일 수 있다(예: F13 규칙 판독의 '못 읽은 LPA 항목' 9개) → 입력칸 이름에 순번을 붙이고,
                    # 같은 번호의 메모는 ' / '로 이어 한 번에 넘긴다(번호가 하나뿐이면 지금까지와 같은 값)
                    n_ = st.text_input(f"판단 보류를 푸는 근거 — {plain.say(i['message'])[:60]}…",key=f"note_{k_i}_{i['id']}", disabled=busy)
                    notes[i["id"]] = " / ".join(x for x in (notes.get(i["id"], ""), n_) if x.strip())
            with st.expander("선택 사항: 조건 값 고치기 · 보류할 때 물을 질문 · 메모 (보통은 비워 두고 [결정 제출]만 누르면 됩니다)"):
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
        st.markdown("#### 3. 결과 — 운용사가 청구한 돈 vs 계약서대로 다시 계산한 돈")
        sm = view.get("summary") or {}
        with st.container(border=True):
            st.markdown("**한눈에 보기**  \n" + "  \n".join(f"- {show(x)}" for x in plain.summary_lines(view)))
        st.markdown("**분기별로 보기**")
        for q in view["quarters"]:
            st.markdown(show(plain.quarter_line(q)))
            with st.expander(f"{q['period']} 숫자 표와 계약서 근거 자세히"):
                st.dataframe([{"항목": r["label"], "운용사 청구액": money(r["billed"]), "계약서대로 계산": money(r["expected"]),
                               "차이(청구−계산)": money(r["diff"]), "확인 필요": "예" if r["flag"] else ""} for r in q["rows"]],
                             hide_index=True, width="stretch")
                dl = core.diagnosis_lines(q)
                if dl:
                    st.caption("  \n".join(show(x) for x in dl))
                el = core.evidence_lines(q)                # C: 그 분기 계산에 적용된 조항(원문 그대로)
                if el:
                    st.caption("  \n".join(show(x) for x in el))
                for x in q["integrity"]:
                    st.caption("보고서 안의 숫자끼리 점검: " + show(plain.say(x)))
                    if plain.say(x) != x:
                        st.caption("원래 문장: " + show(x))
        for c in view.get("carries") or []:                # 분배가 있을 때만(성과보수)
            st.markdown(show(plain.carry_line(c)))
            with st.expander(f"성과보수(분배일 {c['date']}) 숫자와 계약서 근거 자세히"):
                st.markdown(f"운용사 성과보수 청구 {money(c['billed'])} · 계약서대로 계산 {money(c['expected'])} · 차이 **{money(c['diff'])}**")
                dl = core.diagnosis_lines(c)
                if dl:
                    st.caption("  \n".join(show(x) for x in dl))
                if c["evidence"]:
                    st.caption("  \n".join(show(x) for x in c["evidence"]))
                if c["history_flag"]:
                    st.caption("과거 분배 이력이 모델과 다릅니다(별도 확인 항목).")
        with st.expander("자세히: 집계 숫자와 상태 표시"):
            # 큰 숫자 칸(metric)은 화면이 좁으면 금액이 잘려 글자 줄로 보여 준다
            st.markdown(f"검사한 분기 **{sm.get('n_quarters_checked')}개** · 확인 필요 **{sm.get('n_issues')}건** · "
                        f"순 관리보수 청구 차이(기간 누계) **{money(sm.get('net_fee_overbilled_total'))}**")
            st.caption("청구 차이는 청구액 − 재계산액(재계산 기준액 차이)이며 손실액이 아닙니다. 합성 사례 결과입니다.")
            st.markdown(f"상태 표시: **{core.DONE_LABEL}** — 사람은 계약 조건표만 승인했고, 이 결과 자체를 내부적으로 확정하는 승인(결과 발행 승인)은 "
                        "하지 않았다는 뜻입니다. 질의서는 발송하지 않는 초안입니다.")
            jb = sm.get("judgment_basis") or {}
            if jb:
                st.markdown("**판단 출처**(사람·프로그램이 무엇을 근거로 판단했는지 건수): " + " · ".join(f"{k} {v}건" for k, v in jb.items()))
        st.markdown("**에이전트가 만든 문서**")
        t1, t2 = st.tabs(["내부 검토 메모(한국어)", "운용사 질의서 초안(영문, 발송 안 함)"])
        with t1:
            st.markdown(_smaller_headings(show(view.get("review_md"))))     # 메모 제목이 페이지 제목보다 커지지 않게(화면에서만)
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
            st.warning(show(plain.say(view["stop_reason"])))
            _orig([view["stop_reason"]] if plain.say(view["stop_reason"]) != view["stop_reason"] else [], "멈춘 이유")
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
