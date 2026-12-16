"""그래프 실행·중단·재개 도우미 (CLI·평가·웹 내보내기에서 공통 사용)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .agent import build_graph, new_run

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"


def _graph(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    return build_graph(SqliteSaver(conn)), conn


def _pending(graph, cfg):
    st = graph.get_state(cfg)
    for t in st.tasks:
        for it in getattr(t, "interrupts", ()) or ():
            return it.value
    return None


def start(fund_id, fund_dir, *, mode="interactive", memory_dir=None, extractor=None, db_path=None, supersedes=None, revision=1,
          investor=None, review_period=None, amendments_check=None, scope=None, why=None):
    """review_period=(시작일, 종료일): 검토 의뢰 범위(v3.4, 분기 경계). 생략하면 '의뢰 범위 미지정'(하위 호환) — 받은 분기만 검사하고
    그 사실을 모든 출력에 표시한다. scope: 새 차수·재검사가 이전 실행의 고정 범위를 그대로 물려받을 때만 쓴다."""
    memory_dir = memory_dir or OUT / "memory"
    db_path = db_path or OUT / "checkpoints.sqlite"
    from .publish import recover
    recover(publish_root(db_path), fund_id)          # v3.3: 이 펀드에 중간에 끊긴 발행이 있으면 먼저 정리(승인 재사용 판단 전에)
    graph, conn = _graph(db_path)
    run_id, init = new_run(fund_id, fund_dir, memory_dir, mode, extractor, supersedes, revision, investor,
                           review_period=review_period, amendments_check=amendments_check, scope=scope, why=why)
    cfg = {"configurable": {"thread_id": run_id}}
    graph.invoke(init, cfg)
    state, pend = _published(graph, cfg, db_path)
    conn.close()
    _remember_thread(fund_id, run_id, db_path)
    return run_id, state, pend


def publish_root(db_path):
    """발행 위치: 체크포인트 DB와 같은 폴더(CLI는 output/, 시험·평가는 각자의 작업 폴더)."""
    return Path(db_path).parent


def _published(graph, cfg, db_path):
    """그래프가 멈추거나 끝날 때마다 발행 절차를 돌리고(publish.py), 결과를 체크포인트에도 남긴다."""
    from .publish import publish
    state, pend = graph.get_state(cfg).values, _pending(graph, cfg)
    upd = publish(state, pend, publish_root(db_path))
    if upd.get("lock_timeout"):
        # v3.4 항목 4: 투자자 잠금을 얻지 못해 저장하지 못함 → 실행 상태(체크포인트)는 바꾸지 않고 안내만 돌려준다(재실행하면 마저 저장)
        return {**state, "status": upd["status"], "stop_reason": upd["stop_reason"], "published": upd["published"]}, None
    if not pend:
        graph.update_state(cfg, upd, as_node="report")
        state = graph.get_state(cfg).values
    else:
        state = {**state, "published": upd.get("published")}    # 승인 대기 중: 그래프 상태(running)는 그대로, 발행 위치만 덧붙임
        if upd.get("status") == "failed":
            state = {**state, "publish_error": upd.get("stop_reason")}
    return state, pend


def check_latest(run_id, state, db_path):
    """승인은 '최신 실행'의 대기 건에만 할 수 있다(v3.1, 재평가 CLI 기존 파일). 같은 펀드·투자자의 더 새 실행이 있으면 거부.
    v3.2.1: 최신 상태 파일(latest.json)이 없거나 읽을 수 없으면 어느 실행이 최신인지 확인할 수 없으므로 재개하지 않는다.
    (v3.2까지는 파일이 없으면 검사를 건너뛰어, 파일을 지운 뒤 예전 승인 요청이 승인됐다 — v3.1 공식 보고서 C표 3행)
    파일을 원래대로 복구하면 아래의 기존 검사가 그대로 적용되어 최신 실행의 요청만 승인할 수 있다."""
    from .publish import base_dir, read_latest
    root, fund, inv = publish_root(db_path), state["fund_id"], state.get("investor")
    where = base_dir(root, fund, inv) / "latest.json"
    try:
        lt = read_latest(root, fund, inv)
    except (OSError, ValueError) as e:                     # 깨진 JSON(JSONDecodeError)·인코딩 오류·읽기 실패
        raise RuntimeError(f"최신 상태 파일을 읽을 수 없음({where}: {type(e).__name__}) → 어느 실행이 최신인지 확인할 수 없어 승인 재개 중단"
                           " (파일을 복구하거나 run으로 다시 실행)") from None
    if lt is None:
        raise RuntimeError(f"최신 상태 파일이 없음({where}) → 어느 실행이 최신인지 확인할 수 없어 승인 재개 중단"
                           " (파일을 복구하거나 run으로 다시 실행)")
    if not isinstance(lt, dict) or not lt.get("run_id"):
        raise RuntimeError(f"최신 상태 파일의 내용이 올바르지 않음({where}) → 어느 실행이 최신인지 확인할 수 없어 승인 재개 중단"
                           " (파일을 복구하거나 run으로 다시 실행)")
    if lt.get("run_id") != run_id:
        raise RuntimeError(f"실행 {run_id}은(는) 최신 실행이 아님(최신: {lt.get('run_id')}, 상태 {lt.get('status')}) → 이 승인 요청은 쓸 수 없음")
    if lt.get("status") == "awaiting_documents":
        # v3.4: 자료 대기 중인 실행에는 승인할 조건표가 없다 → 거부하고 다음 조치를 안내
        raise RuntimeError(f"실행 {run_id}은(는) 승인 대기 상태가 아님(상태 awaiting_documents: {lt.get('stop_reason')}) → "
                           f"승인할 대상이 없음. 자료를 넣은 뒤 python -m feeguard recheck {fund}")
    if lt.get("status") != "awaiting_approval":
        raise RuntimeError(f"실행 {run_id}은(는) 승인 대기 상태가 아님(상태 {lt.get('status')})")


DECISION_LOCK = ".resume.lock"      # v3.4 항목 4: 결정 잠금(투자자 폴더) — 같은 실행에 두 결정이 동시에 적용되지 않게
DECISION_LOCK_STALE = 600           # 결정 처리에는 그래프 계산이 들어가므로, 살아 있는 프로세스의 잠금은 이보다 오래돼야 버려진 것으로 본다


def resume_lock(db_path, state):
    """결정 잠금. 잠금 순서는 항상 결정 잠금 → 투자자 잠금(발행) → 펀드 승인 기록 잠금."""
    from .memory import file_lock
    from .publish import base_dir
    base = base_dir(publish_root(db_path), state["fund_id"], state.get("investor"))
    base.mkdir(parents=True, exist_ok=True)
    return file_lock(base / DECISION_LOCK, stale=DECISION_LOCK_STALE)


def decision_notice(decision: dict, applied: dict | None, status) -> str | None:
    """중단 뒤 재개 때 낸 결정이 이미 적용된 결정과 다르면 '이번 결정은 적용되지 않음' 안내(같으면 None)."""
    from .agent import DECISION_KO, decision_key
    new = decision_key(decision)
    mine = f"{DECISION_KO.get(new['decision'], new['decision'] or '?')}, {new['approver'] or '?'}"
    if not applied:
        return (f"이번 결정({mine})은 적용되지 않음 — 이 실행에는 이미 결정이 적용돼 있으나 그 내용을 확인할 수 없음"
                f"(이번 변경 전에 만든 실행). 적용된 결과(상태 {status})를 발행함")
    if decision_key(applied) == new:
        return None
    return (f"이번 결정({mine})은 적용되지 않음 — 이 실행에는 이미 {DECISION_KO.get(applied['decision'], applied['decision'])}"
            f"({applied.get('approver') or '?'}, {applied.get('at', '시각 미상')})이 적용돼 있어 그 결과(상태 {status})를 발행함")


def resume(run_id, decision: dict, db_path=None):
    """승인 대기 중인 실행에 사람 결정을 적용한다.
    v3.4 항목 4: 최신 확인 → 대기 요청 확인 → 그래프 재개 → 발행을 투자자별 결정 잠금 하나로 묶는다. 먼저 잠금을 얻은 결정 하나만
    적용되고, 늦은 쪽은 잠금을 얻은 뒤 상태를 다시 읽어 '승인 대기 상태가 아님'으로 거부된다. 잠금을 제한 시간 안에 얻지 못하면
    오류로 멈추지 않고 '다른 결정을 처리하는 중이라 이번 결정은 적용되지 않음'으로 돌려준다."""
    db_path = db_path or OUT / "checkpoints.sqlite"
    graph, conn = _graph(db_path)
    cfg = {"configurable": {"thread_id": run_id}}
    cur = graph.get_state(cfg).values
    if cur.get("fund_id"):
        lock = resume_lock(db_path, cur)
        try:
            lock.__enter__()
        except RuntimeError as e:
            conn.close()
            from .publish import base_dir
            where = base_dir(publish_root(db_path), cur["fund_id"], cur.get("investor")) / "latest.json"
            msg = (f"다른 결정을 처리하는 중이라 이번 결정은 적용되지 않음({e}) → 잠시 뒤 {where}에서 결과를 확인하고, "
                   "아직 승인 대기면 다시 결정")
            return {**cur, "status": "needs_human", "stop_reason": f"승인 거부: {msg}", "decision_notice": msg}, None
    else:
        lock = None
    try:
        state, pend = _resume_locked(graph, cfg, run_id, decision, db_path)
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)
        conn.close()
    if state.get("status") == "superseded":                 # 새 차수는 결정 잠금을 놓은 뒤 시작한다
        # 승인 대기 중 입력이 바뀜 → 이 실행은 닫고, 같은 설정으로 새 차수 실행을 처음부터 시작해 새 승인 요청을 돌려준다(v3.1)
        _, state, pend = start(state["fund_id"], state["fund_dir"], mode=state["mode"], memory_dir=state["memory_dir"],
                               extractor=_extractor_again(run_id, state.get("extractor")), db_path=db_path,
                               supersedes=run_id, revision=state.get("revision", 1) + 1, investor=state.get("investor"),
                               scope=state.get("scope"))
    return state, pend


def _resume_locked(graph, cfg, run_id, decision, db_path):
    """resume()의 본체. 결정 잠금을 쥔 상태에서만 부른다."""
    cur = graph.get_state(cfg).values
    if cur.get("fund_id"):
        from .publish import recover
        recover(publish_root(db_path), cur["fund_id"])   # v3.3: 끊긴 발행을 먼저 정리 → 그 결과로 최신 상태를 판단
        cur = graph.get_state(cfg).values                # v3.4: 잠금을 얻은 뒤의 상태로 다시 판단
    try:
        check_latest(run_id, cur, db_path)
    except RuntimeError as e:
        # 최신이 아닌(또는 대기 중이 아닌) 실행의 승인 요청 → 재개하지 않고 거부한다. 결정 내용은 어디에도 적용되지 않음.
        return {**cur, "status": "needs_human", "stop_reason": f"승인 거부: {e}"}, None
    if _pending(graph, cfg) is not None:
        graph.invoke(Command(resume=decision), cfg)
        return _published(graph, cfg, db_path)
    # v3.4 항목 4: 대기 중인 승인 요청이 없음 = 결정이 이미 이 실행에 적용됐고 발행 중에 끊긴 경우. 새 결정은 넣지 않고(넣어도
    # 그래프가 쓰지 않는다) 남은 단계를 마친 뒤 이미 적용된 결정의 결과를 발행한다. 결정이 다르면 그 사실을 알린다.
    if graph.get_state(cfg).next:
        graph.invoke(None, cfg)
    done = graph.get_state(cfg).values
    from .publish import PUBLIC_STATUS
    notice = decision_notice(decision, done.get("applied_decision"), PUBLIC_STATUS.get(done.get("status"), done.get("status")))
    if notice:
        from .agent import ev
        graph.update_state(cfg, {"decision_notice": notice, "events": [ev("approve", "Human-in-the-loop", notice, "!")]}, as_node="report")
    state, pend = _published(graph, cfg, db_path)
    if notice:
        state = {**state, "decision_notice": notice}
    return state, pend


def approve_result(fund_id, run_id, approver, *, db_path=None, investor=None, comment=""):
    """결과 발행 승인(v3.4 항목 4): 지정한 실행의 결과 초안(스냅샷)을 내부 확정한다. 조건 승인과 별도 기록. 외부 발송 승인이 아님.
    반환 {"status": "approved" | "refused" | "recorded_display_pending", "reasons", "record", "message"}."""
    from .release import approve
    return approve(publish_root(db_path or OUT / "checkpoints.sqlite"), fund_id, run_id, approver, investor=investor, comment=comment)


def cancel_result(fund_id, approval_id, by, reason, *, db_path=None):
    """결과 발행 승인 취소(기록은 지우지 않고 취소자·시각·사유를 남김)."""
    from .release import cancel
    return cancel(publish_root(db_path or OUT / "checkpoints.sqlite"), fund_id, approval_id, by, reason)


def result_history(fund_id, *, db_path=None, investor=None):
    """결과 발행 승인 기록 조회(읽기 전용)."""
    from .release import history
    return history(publish_root(db_path or OUT / "checkpoints.sqlite"), fund_id, investor=investor)


def recheck(fund_id, investor=None, db_path=None):
    """자료 대기(awaiting_documents) 중인 업무를 다시 검사한다(v3.4).
    이 펀드·투자자의 최신 실행이 자료 대기일 때만, 그 실행에 고정된 의뢰 범위·폴더·모드를 그대로 써서 새 차수를 시작한다.
    아직 자료가 없으면 다시 자료 대기로 끝난다. 반환: (새 실행 ID, 상태, 승인 요청 또는 None)."""
    from .publish import read_latest, recover
    from .resolve import investor_key
    db_path = db_path or OUT / "checkpoints.sqlite"
    inv = (investor or investor_key()).strip().lower()
    recover(publish_root(db_path), fund_id)
    lt = read_latest(publish_root(db_path), fund_id, inv)
    if not lt or lt.get("status") != "awaiting_documents":
        raise RuntimeError(f"{fund_id}(투자자 {inv}): 자료 대기 중인 최신 실행이 없음(최신 상태 {(lt or {}).get('status')}) → recheck 대상 아님")
    graph, conn = _graph(db_path)
    old = graph.get_state({"configurable": {"thread_id": lt["run_id"]}}).values
    conn.close()
    if not old.get("fund_dir"):
        raise RuntimeError(f"실행 {lt['run_id']}의 기록을 찾을 수 없음 → run으로 다시 시작")
    return start(fund_id, old["fund_dir"], mode=old["mode"], memory_dir=old["memory_dir"],
                 extractor=_extractor_again(lt["run_id"], old.get("extractor")), db_path=db_path,
                 supersedes=lt["run_id"], revision=old.get("revision", 1) + 1, investor=old.get("investor"),
                 scope=old.get("scope"), why="이 자료 대기로 끝남(recheck)")


def _extractor_again(old_run_id, name):
    """새 차수 실행에 같은 추출기를 쓴다(같은 프로세스면 그 객체, 아니면 이름으로 다시 만든다)."""
    from .agent import RUNTIME
    ex = RUNTIME.get(old_run_id, {}).get("extractor")
    if ex is not None:
        return ex
    if name and str(name).startswith("claude:"):
        from .extract import ClaudeExtractor
        return ClaudeExtractor(model=str(name).split(":", 1)[1])
    return None


def _remember_thread(fund_id, run_id, db_path):
    """펀드별 마지막 실행 기록. v3.3: 잠금 + 원자적 저장(동시 실행·강제 종료에도 파일이 깨지거나 기록이 사라지지 않게)."""
    from .memory import atomic_write, file_lock
    p = Path(db_path).with_name("threads.json")
    with file_lock(p.with_name("threads.json.lock")):
        try:
            m = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except ValueError:
            m = {}
        m[fund_id] = run_id
        atomic_write(p, json.dumps(m, indent=1))


def last_thread(fund_id, db_path=None):
    p = Path(db_path or OUT / "checkpoints.sqlite").with_name("threads.json")
    return json.loads(p.read_text(encoding="utf-8")).get(fund_id) if p.exists() else None
