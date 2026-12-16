"""발행 절차 (v3.1, 2026-12 재평가 4절·5절, 평가자 보완 ⑦).

계산이 끝난 뒤의 저장·승인 기록·최신본 공개를 '하나의 절차'로 묶는다. CLI뿐 아니라 runner(프로그램 내부 실행)에서도 같다.

  1. 임시 폴더에 결과를 쓴다(실행 기록 run.json, 내부 검토 메모, 질의서 초안, 승인 요청서 등)
  2. 필수 파일이 모두 있고 쓴 내용과 지문이 같은지 확인한다
  3. 정식 실행 폴더로 원자적으로 옮긴다            output/<펀드>/<투자자>/runs/<실행ID>/<순번>-<상태>/
  4. (완료인 경우) 조건 승인을 장기 메모리에 저장한다 — 보고서에 적힌 승인 버전과 실제 저장 버전이 같아야 한다
  5. 최신 상태 파일을 갱신한다                    output/<펀드>/<투자자>/latest.json

v3.3(2026-12-13 재검증 정정서 4절):
  · 완료 발행은 승인 기록 잠금 안에서 한다 → 같은 펀드의 투자자 둘을 동시에 승인해도 버전이 꼬이지 않는다.
    보고서에 미리 적은 승인 버전이 그 사이 달라졌으면 실패시키지 않고 실제 버전으로 보고서를 다시 쓴다.
  · 옮기기 직전에 발행 진행 표시(.publishing.json)를 남기고, 최신 상태까지 쓴 뒤 지운다. 프로세스가 중간에 죽으면
    다음 실행·재개·승인 때 recover()가 결과 파일 지문과 승인 기록을 대조해 '완료로 마무리' 또는 '실패로 정리(승인 기록 되돌림)'한다.

모든 단계가 성공해야만 status=done 이다. 어느 단계든 실패하면 실패 기록(FAILED.json)을 남기고, 저장한 승인 기록은 되돌리고,
latest.json은 '실패'를 가리킨다(이전 실행의 질의서가 최신본으로 남지 않음). 실행이 중단·보류·반려돼도 latest.json은 그 실행을 가리킨다.
최신본은 펀드·투자자별로 분리된다(같은 펀드의 다른 투자자 결과를 가리키지 않음).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from contextlib import nullcontext

from .memory import ApprovalMemory, atomic_write, file_lock

JOURNAL = ".publishing.json"     # 발행 진행 표시(v3.3). 발행이 끝나면 지운다. 남아 있으면 중간에 끊긴 발행 → recover()가 정리
PUBLISH_LOCK = ".publish.lock"   # v3.4 항목 4: 투자자 잠금 — 발행·복구가 같은 투자자 폴더를 동시에 고치지 않게


def investor_lock(base, timeout=None):
    """투자자 폴더 잠금(v3.4 항목 4). 잠금 순서는 항상 결정 잠금(runner) → 투자자 잠금 → 펀드 승인 기록 잠금."""
    return file_lock(Path(base) / PUBLISH_LOCK, timeout=timeout)


def _read_latest_state(base: Path) -> tuple[dict | None, str]:
    """latest.json 읽기: (내용, 'ok' | 'missing' | 'unreadable')."""
    p = Path(base) / "latest.json"
    if not p.exists():
        return None, "missing"
    try:
        lt = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "unreadable"
    return (lt, "ok") if isinstance(lt, dict) and lt.get("run_id") else (None, "unreadable")


def investor_slug(investor: str | None) -> str:
    """투자자별 폴더 이름. 읽기 쉬운 부분 + 이름 전체의 지문 8자리(v3.2).
    v3.1은 영문·숫자만 남겨, 기호만 다른 이름이나 한글 이름(전부 'unknown')이 같은 폴더를 썼다."""
    name = " ".join((investor or "unknown").lower().split())
    readable = re.sub(r"[^a-z0-9]+", "-", name).strip("-") or "investor"
    return f"{readable[:40]}-{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}"


def base_dir(root, fund_id: str, investor: str | None) -> Path:
    return Path(root) / fund_id / investor_slug(investor)


def read_latest(root, fund_id: str, investor: str | None) -> dict | None:
    p = base_dir(root, fund_id, investor) / "latest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _write_atomic(path: Path, text: str):
    # 항상 UTF-8 '바이트'로 쓴다(v3.2). 글자 모드로 쓰면 Windows에서 줄바꿈이 CRLF로 바뀌어, 쓰기 전에 계산한 지문과
    # 저장된 파일의 지문이 달라진다(2026-12-12 재평가 결함 5). v3.3: Windows 교체 거부 시 짧게 재시도(memory.atomic_write).
    atomic_write(path, text)


def _rerender(state: dict, version: int) -> dict:
    """보고서에 적힌 '저장될 승인 버전'을 실제 버전으로 고쳐 보고서를 다시 만든다(v3.3, 동시 승인)."""
    from . import report
    ap = {**state["approval"], "pending_version": version}
    ts = re.sub(r"(신규 승인) v\d+", lambda m: f"{m.group(1)} v{version}", state.get("terms_source") or "")
    st = {**state, "approval": ap, "terms_source": ts}
    st["report"] = report.build(st)
    return st


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


PUBLIC_STATUS = {"report_ready": "done"}       # 그래프가 끝난 상태 → 발행 후 상태


def publish(state: dict, pending: dict | None, root) -> dict:
    """반환: 상태에 덧붙일 값(status, stop_reason, published, 그리고 완료 시 approval·terms_source).
    v3.4 항목 4: 발행 전체를 투자자 잠금 안에서 한다. latest.json이 다른 실행을 가리키거나(없거나 읽을 수 없거나) 하면 저장을 시작하기 전에
    진행 표시(prepare)를 남기고 latest.json을 '저장 중(publishing)'으로 바꾼다 → 중간에 죽어도 옛 결과가 현재 결과로 보이지 않는다.
    폴더를 옮기기 직전의 진행 표시(move)는 모든 상태의 발행에 남긴다(이전에는 신규 조건 승인 발행에만)."""
    base = base_dir(root, state["fund_id"], state.get("investor"))
    base.mkdir(parents=True, exist_ok=True)
    lk = investor_lock(base)
    try:
        lk.__enter__()
    except RuntimeError as e:
        # v3.4 항목 4: 투자자 잠금을 제한 시간 안에 얻지 못함 → 오류로 멈추지 않고 안내. 기존 기록·latest.json은 바꾸지 않는다.
        # 실행 상태(체크포인트)도 '실패'로 바꾸지 않아, 같은 명령을 다시 실행하면 이미 적용된 결정의 결과를 마저 저장한다.
        prev, how = _read_latest_state(base)
        same = how == "ok" and prev.get("run_id") == state["run_id"]
        msg = (f"결정은 적용됐지만 결과를 저장하지 못함({e}) — 같은 명령을 다시 실행하면 마저 저장함" if same
               else f"결과를 저장하지 못함({e}) — 다시 실행")
        return {"status": "failed", "stop_reason": msg, "lock_timeout": True,
                "published": {"dir": None, "latest": str(base / "latest.json"), "files": []}}
    try:
        if (base / JOURNAL).exists():                       # 이 투자자에 끊긴 발행이 남아 있으면 먼저 정리(진행 표시를 덮어쓰지 않게)
            _recover_locked(base, state["fund_id"])
        return _publish_locked(state, pending, base)
    finally:
        lk.__exit__(None, None, None)


def _publish_locked(state: dict, pending: dict | None, base: Path) -> dict:
    """publish()의 본체. 투자자 잠금을 쥔 상태에서만 부른다."""
    fund, rid = state["fund_id"], state["run_id"]
    investor = state.get("investor")
    run_dir = base / "runs" / rid
    run_dir.mkdir(parents=True, exist_ok=True)
    graph_status = "awaiting_approval" if pending else state.get("status", "unknown")
    seq = len([p for p in run_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]) + 1
    final = run_dir / f"{seq:02d}-{'report' if graph_status == 'report_ready' else graph_status}"
    stage = run_dir / f".stage-{uuid.uuid4().hex[:8]}"
    upd: dict = {}
    saved = None                                                # 이번 발행이 저장한 조건 승인 기록(실패하면 ID로 되돌림)
    mem = ApprovalMemory(state["memory_dir"], scripted=state.get("mode") == "scripted")
    need_mem = graph_status == "report_ready" and not (state.get("approval") or {}).get("version")
    journal = base / JOURNAL
    status_doc: dict = {}
    aid = None
    if need_mem:                                                # 조건 승인 ID: 보고서 작성 때 정한 것(없으면 = 이번 변경 전 실행 → 지금 발급)
        aid = state["approval"].get("pending_id") or uuid.uuid4().hex
        state = {**state, "approval": {**state["approval"], "pending_id": aid}}
    jbase = {"run_id": rid, "fund_id": fund, "investor": investor, "final": str(final), "memory_dir": str(state["memory_dir"]),
             "scripted": state.get("mode") == "scripted", "need_memory": need_mem, "approval_id": aid}
    try:
        prev, how = _read_latest_state(base)
        if not (how == "ok" and prev.get("run_id") == rid):
            # v3.4 항목 4: 새 실행의 발행 — 저장을 시작하기 전에 '저장 중'을 먼저 표시한다. 이 뒤 어디서 끊겨도
            # 이전 실행의 결과가 현재 결과로 보이지 않는다(복구가 이 실행을 마무리하거나 실패로 정리).
            prev_desc = prev["run_id"] if how == "ok" else {"missing": "없음", "unreadable": "읽을 수 없음"}[how]
            now = datetime.now().isoformat(timespec="seconds")
            _write_atomic(journal, json.dumps({**jbase, "phase": "prepare", "previous_run_id": prev_desc, "started": now},
                                              ensure_ascii=False, indent=1))
            _write_atomic(base / "latest.json", json.dumps(
                {"run_id": rid, "status": "publishing", "previous_run_id": prev_desc,
                 "stop_reason": f"저장 중 — 끝나지 않으면 현재 결과 없음(이전 실행 {prev_desc}의 결과는 현재 결과가 아님)",
                 "dir": None, "files": [], "revision": state.get("revision", 1), "supersedes": state.get("supersedes"), "updated": now},
                ensure_ascii=False, indent=1))
        with (mem.lock(fund) if need_mem else nullcontext()):
            if need_mem:
                nv = mem.next_version(fund)                     # v3.4: 잠금 안에서 확정한 실제 저장 번호(발급한 적 있는 가장 큰 번호 + 1)
                if state["approval"].get("pending_version") != nv:
                    state = _rerender(state, nv)                # 동시 승인으로 버전이 밀렸으면 보고서를 실제 버전으로 다시 쓴다
                    upd.update({"report": state["report"], "approval": state["approval"], "terms_source": state["terms_source"]})
            stage.mkdir()
            files: dict[str, str] = {}

            def put(name, text):
                data = text.encode("utf-8")
                (stage / name).write_bytes(data)                       # 바이트 그대로(줄바꿈 변환 없음) → 지문이 운영체제와 무관
                files[name] = hashlib.sha256(data).hexdigest()

            rep = state.get("report") or {}
            if graph_status == "report_ready":
                put("review.md", rep["review_md"])
                put("letter_draft.md", rep["letter_md"])
            if pending:
                put("approval_request.json", json.dumps(pending, ensure_ascii=False, indent=1, default=str))
            if state.get("hold_request"):
                put("data_request.md", state["hold_request"]["letter_md"])
            elif graph_status == "awaiting_documents":                 # v3.4: 의뢰 범위의 분기 보고서 미수령 → 자료 요청서(초안)
                from .agent import data_request_md
                put("data_request.md", data_request_md(state))
            run_text = json.dumps({**state, "status_note": "최종 상태(done/failed)는 같은 폴더의 STATUS.json과 latest.json 기준"},
                                  ensure_ascii=False, indent=1, default=str)
            put("run.json", run_text)
            required = {"report_ready": ["review.md", "letter_draft.md", "run.json"], "awaiting_approval": ["approval_request.json", "run.json"],
                        "awaiting_documents": ["data_request.md", "run.json"]}
            for name in required.get(graph_status, ["run.json"]):
                if name not in files or _sha(stage / name) != files[name]:
                    raise RuntimeError(f"필수 결과 파일 확인 실패: {name}")
            status_doc = {"run_id": rid, "fund_id": fund, "investor": investor, "status": "publishing" if graph_status == "report_ready" else graph_status,
                          "stop_reason": state.get("stop_reason"), "revision": state.get("revision", 1), "supersedes": state.get("supersedes"),
                          "files": files, "written_at": datetime.now().isoformat(timespec="seconds")}
            extra: dict = {}
            if graph_status == "report_ready":
                # v3.4 항목 4: 결과는 항상 '결과 초안'. 결과 발행 승인이 가리킬 스냅샷을 저장된 run.json에서 만든다(승인 때 같은 방식으로 다시 계산).
                from . import release
                snap = release.snapshot(json.loads(run_text), files)
                sh = release.snapshot_hash(snap)
                rel = release.draft_release(snap)
                status_doc.update(snapshot=snap, snapshot_hash=sh, release=rel)
                extra = {"release": rel, "snapshot_hash": sh, "condition_approval": {k: snap["condition_approval"][k]
                                                                                     for k in ("approval_id", "version", "reused")}}
            (stage / "STATUS.json").write_bytes(json.dumps(status_doc, ensure_ascii=False, indent=1).encode("utf-8"))
            public = PUBLIC_STATUS.get(graph_status, graph_status)
            latest = {"run_id": rid, "status": public, "stop_reason": state.get("stop_reason"), "dir": str(final),
                      # 질의서는 초안이다. 이 도구는 발송하지 않으며 발송 승인은 기록되지 않았다(사용자 결정 (가)안, 2026-12-10)
                      "external_dispatch": "not approved (draft only)" if graph_status == "report_ready" else None,
                      "files": sorted(files), "revision": state.get("revision", 1), "supersedes": state.get("supersedes"),
                      "updated": None, **extra}
            # 발행 진행 표시(중단 복구용). v3.3은 신규 조건 승인 발행에만 남겼으나, v3.4 항목 4부터 모든 상태의 발행에 남긴다
            # (보류·승인 대기·자료 대기 발행이 폴더를 옮긴 뒤 끊겨도 복구가 그 상태로 마무리).
            _write_atomic(journal, json.dumps({**jbase, "phase": "move", "files": files,
                                               "version": state["approval"]["pending_version"] if need_mem else None,
                                               "status_doc": status_doc, "latest": latest,
                                               "started": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=1))
            os.replace(stage, final)                                                    # 원자적 이동
            if graph_status == "report_ready":
                ap = state["approval"]
                if not ap.get("version"):
                    want = ap.get("pending_version")
                    rec = mem.save(fund, {k: v for k, v in ap.items() if k != "pending_version"})
                    saved = rec
                    if want and rec["version"] != want:
                        raise RuntimeError(f"승인 기록 버전 불일치(보고서 v{want} ≠ 저장 v{rec['version']})")
                    upd["approval"] = rec
                status_doc["status"] = "done"
                _write_atomic(final / "STATUS.json", json.dumps(status_doc, ensure_ascii=False, indent=1))
            latest["updated"] = datetime.now().isoformat(timespec="seconds")
            _write_atomic(base / "latest.json", json.dumps(latest, ensure_ascii=False, indent=1))
            journal.unlink(missing_ok=True)
        upd.update({"status": public, "published": {"dir": str(final), "latest": str(base / "latest.json"), "files": sorted(files)}})
        return upd
    except Exception as e:                                                          # 발행 실패: 기록 남기고 공개·승인 차단
        if saved:                                   # v3.4: 번호가 아니라 고유 ID로 되돌린다(그 사이 다른 투자자가 저장한 기록을 지우지 않음)
            try:
                with mem.lock(fund):
                    mem.withdraw(fund, saved["approval_id"], f"발행 실패 되돌림: {type(e).__name__}: {e}")
            except Exception:
                pass
        where = final if final.exists() else stage
        try:                                    # v3.2: 실행 폴더 안의 상태 파일도 '실패'로 고친다(done으로 남지 않게)
            if (where / "STATUS.json").exists():
                status_doc.update(status="failed", error=f"{type(e).__name__}: {e}")
                _write_atomic(where / "STATUS.json", json.dumps(status_doc, ensure_ascii=False, indent=1))
        except Exception:
            pass
        try:
            where.mkdir(parents=True, exist_ok=True)
            (where / "FAILED.json").write_bytes(json.dumps({"run_id": rid, "error": f"{type(e).__name__}: {e}",
                                                            "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=1)
                                                .encode("utf-8"))
            _write_atomic(base / "latest.json", json.dumps({"run_id": rid, "status": "failed", "stop_reason": f"발행 실패: {type(e).__name__}: {e}",
                                                            "dir": str(where), "files": [], "updated": datetime.now().isoformat(timespec="seconds")},
                                                           ensure_ascii=False, indent=1))
            journal.unlink(missing_ok=True)
        except Exception:
            pass
        return {"status": "failed", "stop_reason": f"발행 실패: {type(e).__name__}: {e} (질의서 공개·승인 기록 저장 안 함)",
                "published": {"dir": str(where), "latest": str(base / "latest.json"), "files": []}}


def recover(root, fund_id: str) -> list[str]:
    """중간에 끊긴 발행을 정리한다(v3.3, 재검증 정정서 4절 '발행 중 실제 프로세스 강제 종료').
    발행 진행 표시(.publishing.json)가 남은 투자자 폴더마다:
      · 실행 폴더의 결과 파일 지문이 모두 맞고(신규 조건 승인 발행이면 그 승인 기록도 확인되면) → 진행 표시에 적힌 상태로 마무리
      · 그렇지 않으면 → 이 실행이 저장한 승인 기록을 되돌리고 상태 파일·최신 상태를 '실패'로 정리(다시 실행하면 새로 승인받음)
    정리 내용은 그 폴더의 recovery.log와 최신 상태 파일의 recovered 항목에 남긴다. 반환: 사람이 읽을 정리 내역.
    v3.4 항목 4: 투자자 폴더마다 투자자 잠금을 잡고 정리한다(발행과 같은 잠금 → 진행 중인 발행과 겹치지 않음). 이 프로세스가
    지금 그 폴더에 발행 중이면(잠금을 이 프로세스가 쥐고 있음) 건너뛴다 — 잠금은 다시 잡을 수 없고, 그 발행이 스스로 마무리한다.
    v3.4 항목 4(②-나): 결과 발행 승인 기록이 있는 폴더는 기록을 기준으로 STATUS.json·latest.json의 승인 표시를 맞춘다(release._reconcile_locked)."""
    from .memory import lock_held
    from .release import RECORDS, _reconcile_locked
    msgs = []
    def shows_release(p):                       # 보완: 기록 파일이 없어도 latest.json이 승인·취소를 표시하면 맞추기 대상
        lt, how = _read_latest_state(p.parent)
        return how == "ok" and isinstance(lt.get("release"), dict) and lt["release"].get("state") in ("approved", "cancelled")
    bases = sorted({p.parent for p in Path(root, fund_id).glob(f"*/{JOURNAL}")} | {p.parent for p in Path(root, fund_id).glob(f"*/{RECORDS}")}
                   | {p.parent for p in Path(root, fund_id).glob("*/latest.json") if shows_release(p)})
    for base in bases:
        if lock_held(base / PUBLISH_LOCK):
            continue
        with investor_lock(base):
            m = _recover_locked(base, fund_id)
            msgs += [m] if m else []
            msgs += [f"{base.name}: {x}" for x in _reconcile_locked(base)]
    return msgs


def _recover_locked(base: Path, fund_id: str) -> str | None:
    """끊긴 발행 하나를 정리한다. 투자자 잠금을 쥔 상태에서만 부른다(잠금을 얻은 뒤 진행 표시가 아직 있는지 다시 확인).
    진행 표시의 단계(phase):
      prepare : 저장 준비 중 끊김(결과 폴더 없음) → 이 실행 '실패'(현재 결과 없음, 이전 결과는 현재 결과가 아님)
      move    : 폴더를 옮기기 직전에 남긴 표시 → 결과 폴더의 지문이 맞으면 표시에 적힌 상태로 마무리
                (신규 조건 승인이 필요한 발행은 그 승인 기록이 ID로 확인될 때만 완료), 아니면 실패로 정리(저장한 조건 승인은 ID로 되돌림)
    이번 변경 전에 남은 진행 표시(phase·승인 ID 없음)는 그때의 뜻대로 읽는다: 신규 조건 승인 발행, 폴더를 옮기기 직전(승인 기록은 실행 ID·번호로 확인)."""
    j = base / JOURNAL
    if not j.exists():                                   # 그 사이 정상적으로 끝난 발행
        return None
    now = datetime.now().isoformat(timespec="seconds")
    try:
        jd = json.loads(j.read_text(encoding="utf-8"))
        rid, final = jd["run_id"], Path(jd["final"])
        mem = ApprovalMemory(jd["memory_dir"], scripted=bool(jd.get("scripted")))
    except (OSError, ValueError, KeyError, TypeError):
        _write_atomic(base / "latest.json", json.dumps({"run_id": None, "status": "failed", "stop_reason": "발행 진행 표시가 손상됨 → 마지막 발행 결과를 확인할 수 없음(다시 실행)",
                                                        "dir": None, "files": [], "updated": now}, ensure_ascii=False, indent=1))
        j.unlink(missing_ok=True)
        return f"{base.name}: 발행 진행 표시 손상 → 최신 상태를 실패로 정리"
    legacy = "phase" not in jd
    phase = jd.get("phase") or "move"
    need_mem = True if legacy else bool(jd.get("need_memory"))
    files = jd.get("files") or {}
    ok = phase == "move" and final.is_dir() and bool(files) and all((final / n).is_file() and _sha(final / n) == h for n, h in files.items())
    with (mem.lock(fund_id) if need_mem else nullcontext()):
        rec = None
        if need_mem:
            rec = mem.find_id(fund_id, jd["approval_id"]) if jd.get("approval_id") else mem.find_run(fund_id, rid)
        rec_ok = not need_mem or (rec is not None and (not legacy or rec.get("version") == jd.get("version")))
        if ok and rec_ok:
            lt = jd["latest"]
            public = lt.get("status") or "done"
            note = (f"발행 중단 복구({now}): 결과 파일 지문" + (f"과 조건 승인 기록 v{rec['version']}" if rec else "")
                    + f"을 확인해 {public}(으)로 마무리")
            _write_atomic(final / "STATUS.json", json.dumps({**jd["status_doc"], "status": public, "recovered": note}, ensure_ascii=False, indent=1))
            _write_atomic(base / "latest.json", json.dumps({**lt, "updated": now, "recovered": note}, ensure_ascii=False, indent=1))
        else:
            if phase == "prepare":
                why = (f"저장 준비 중 중단 → 현재 결과 없음(이전 실행 {jd.get('previous_run_id', '?')}의 결과는 현재 결과가 아님)")
            else:
                why = ("결과 파일이 없거나 지문이 다름" if not ok else "조건 승인 기록이 저장되기 전에 중단됨" if not rec
                       else "조건 승인 기록 번호가 보고서와 다름")
            if rec:
                mem.withdraw(fund_id, ApprovalMemory.record_id(fund_id, rec), f"발행 중단 복구: {why}")
            note = f"발행 중단 복구({now}): {why} → " + (f"조건 승인 기록 v{rec['version']} 되돌림, " if rec else "") + "실패로 정리(다시 실행하면 새로 승인받음)"
            if final.is_dir() and isinstance(jd.get("status_doc"), dict):
                _write_atomic(final / "STATUS.json", json.dumps({**jd["status_doc"], "status": "failed", "error": note}, ensure_ascii=False, indent=1))
            _write_atomic(base / "latest.json", json.dumps({"run_id": rid, "status": "failed", "stop_reason": note,
                                                            "dir": str(final) if final.is_dir() else None, "files": [], "updated": now, "recovered": note},
                                                           ensure_ascii=False, indent=1))
        with open(base / "recovery.log", "ab") as f:
            f.write((f"{rid}\t{note}\n").encode("utf-8"))
        j.unlink(missing_ok=True)
    return f"{base.name}/{rid}: {note}"
