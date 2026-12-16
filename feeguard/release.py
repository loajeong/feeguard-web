"""결과 발행 승인 (v3.4 항목 4) — 조건 승인과 따로 기록하는 '이 결과'의 승인.

  · 조건 승인(장기 메모리, memory.py)   : 계약조건표를 승인한 기록. 같은 계약·조건이면 다음 실행에서 재사용된다.
  · 결과 초안(status done, release draft): 계산·검토가 끝난 결과. 조건만 승인된 상태이며 결과 발행 승인 전이다.
  · 결과 발행 승인(이 파일)             : 특정 실행의 결과(스냅샷)를 사람이 확인해 내부 확정한 기록. 외부 발송 승인은 아니다.

기록 파일   output/<펀드>/<투자자>/result_approvals.json = {"last_number": n, "records": [...]}
             승인 ID = UUID, 화면용 번호 = R1, R2 … (last_number로 발급, 다시 쓰지 않음). 취소해도 지우지 않는다.
허용 목록   <발행 위치>/result_approvers.json = {"approvers": ["홍길동", ...]} (BOM 허용, 이름은 앞뒤 공백만 제거 후 정확히 일치).
             이름 입력은 본인 인증이 아니다(로그인 없음).
불변식      최신 결과(latest.json) · 그 결과의 STATUS.json · 결과 승인 기록이 같은 승인 ID를 가리킨다.
             기록 → STATUS → latest 순서로 쓰고(투자자 잠금 안), 중간에 끊기면 _reconcile_locked가 기록을 기준으로 표시를 맞춘다.
             표시는 기록보다 '덜' 말할 수는 있어도 '더' 말하지 않는다. 기록 파일을 읽을 수 없으면 아무것도 고치지 않는다.
한계        서명이 없다. 결과 파일과 기록(스냅샷 지문 포함)을 함께 고치면 알아채지 못한다. 관계형 DB가 아니라 파일 잠금 + 원자적 쓰기.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from . import RULES_VERSION, code_fingerprint
from .memory import ApprovalMemory, atomic_write

RECORDS = "result_approvals.json"
ALLOWLIST = "result_approvers.json"
CORE_KEYS = ("run_id", "fund_id", "investor", "mode", "fund_dir", "memory_dir", "scope", "scope_specified", "statements", "documents",
             "input_manifest", "mfn_evidence", "condition_approval", "terms_hash", "results_hash", "verification", "n_issues")


class Unreadable(Exception):
    pass


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ============================================================ 스냅샷
def core(r: dict) -> dict:
    """실행 기록(run.json을 읽은 값)에서 결과를 결정한 것들을 모은다. 발행 때와 승인 때 같은 함수·같은 입력(run.json)으로 계산한다."""
    ap = r.get("approval") or {}
    res = r.get("results") or {}
    sc = r.get("scope") or {}
    evid = [{"file": e.get("file"), "path": e.get("path"), "sha256": e.get("sha256")}
            for x in ap.get("resolutions") or [] for e in [x.get("evidence") if isinstance(x, dict) else None]
            if isinstance(e, dict) and e.get("sha256")]
    return {"run_id": r.get("run_id"), "fund_id": r.get("fund_id"), "investor": r.get("investor"), "mode": r.get("mode"),
            "fund_dir": r.get("fund_dir"), "memory_dir": r.get("memory_dir"),
            "scope": sc or None, "scope_specified": bool(sc.get("period_start")),
            "statements": [{"period": (x.get("quarter") or {}).get("period"), "sha256": x.get("sha256")}
                           for x in r.get("statements") or [] if isinstance(x, dict)],
            "documents": [{"doc_id": d.get("doc_id"), "sha256": d.get("sha256")} for d in r.get("docs") or [] if isinstance(d, dict)],
            "input_manifest": r.get("input_manifest") or {},
            "mfn_evidence": evid,
            "condition_approval": {"approval_id": ap.get("approval_id") or ap.get("pending_id"),
                                   "version": ap.get("version") or ap.get("pending_version"),
                                   "reused": bool(ap.get("reused_from_id") or ap.get("reused_from_version")),
                                   "rules_version": ap.get("rules_version")},
            "terms_hash": _h(ap.get("timeline")),
            "results_hash": _h(res),
            "verification": [cv.get("status") for cv in res.get("coverage") or []],
            "n_issues": ((r.get("report") or {}).get("summary") or {}).get("n_issues")}


def snapshot(run: dict, files: dict) -> dict:
    """결과 발행 승인이 가리킬 스냅샷: 요청 범위·보고서와 증빙·확정 조건·계산 결과·검증 상태·규칙 버전·코드 지문·결과 파일 지문."""
    return {**core(run), "files": {k: v for k, v in files.items() if k in ("review.md", "letter_draft.md", "run.json")},
            "rules_version": RULES_VERSION, "code_fingerprint": code_fingerprint(), "created": _now()}


def snapshot_hash(snap: dict) -> str:
    return _h(snap)


# ============================================================ 표시
def _cond_text(snap_or_cond: dict) -> str:
    c = snap_or_cond.get("condition_approval") if "condition_approval" in snap_or_cond else snap_or_cond
    c = c or {}
    return f"조건 승인 v{c.get('version')} {'재사용' if c.get('reused') else '신규'}"


def draft_release(snap: dict) -> dict:
    return {"state": "draft", "approval_id": None,
            "label": f"결과 초안 — 조건만 승인됨({_cond_text(snap)}), 결과 발행 승인 전(이 결과를 사람이 확정한 기록 없음)"}


def release_of(rec: dict) -> dict:
    if rec.get("state") == "cancelled":
        return {"state": "cancelled", "approval_id": rec["approval_id"], "number": rec["number"],
                "label": f"결과 발행 승인 취소됨 {rec['number']}({rec.get('cancelled_by')}, {rec.get('cancelled_at')}: {rec.get('cancel_reason')})"
                         " — 유효한 결과 발행 승인 아님"}
    return {"state": "approved", "approval_id": rec["approval_id"], "number": rec["number"], "approver": rec.get("approver"),
            "approved_at": rec.get("approved_at"),
            "label": f"결과 발행 승인됨 {rec['number']}({rec.get('approver')}, {rec.get('approved_at')}) — 내부 확정 · 외부 발송 승인 아님(질의서는 초안)"}


LEGACY_LABEL = "예전 형식 — 결과 발행 승인 기록 없음(승인된 것으로 보지 않음)"


# ============================================================ 기록·허용 목록 읽기
def read_records(base: Path) -> dict:
    """없음 = 0건(정상). 읽을 수 없음(JSON·형식·인코딩 오류) = Unreadable — 호출하는 쪽은 파일을 덮어쓰지 않는다."""
    p = Path(base) / RECORDS
    if not p.exists():
        return {"last_number": 0, "records": []}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        problem = _records_problem(d)
        if problem:
            raise ValueError(problem)
        return d
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise Unreadable(f"결과 승인 기록 파일을 읽을 수 없음 → 승인 여부 확인 불가({p}: {type(e).__name__}: {e})") from None


def _records_problem(d) -> str | None:
    """기록 파일 형식 검사(v3.4 항목 4 보완). 하나라도 어긋나면 '읽을 수 없음'으로 보고 파일을 고치지 않는다."""
    if not isinstance(d, dict) or not isinstance(d.get("records"), list):
        return "records 목록이 없음"
    if "last_number" not in d:                  # 파일이 있으면 마지막 번호가 반드시 있어야 한다(0으로 보면 R번호가 다시 발급됨)
        return "last_number가 없음"
    ln = d["last_number"]
    if not isinstance(ln, int) or isinstance(ln, bool) or ln < 0:
        return f"last_number가 0 이상의 정수가 아님({ln!r})"
    nums = []
    for i, r in enumerate(d["records"]):
        if isinstance(r, dict) and isinstance(r.get("number"), str):
            m = re.fullmatch(r"R(\d+)", r["number"])
            if not m:
                return f"{i + 1}번째 기록의 number가 R+숫자 형식이 아님({r['number']!r})"
            nums.append(int(m.group(1)))
    if nums and ln < max(nums):
        return f"last_number({ln})가 기록에 있는 가장 큰 번호 R{max(nums)}보다 작음"
    for i, r in enumerate(d["records"]):
        if not isinstance(r, dict):
            return f"{i + 1}번째 기록이 객체가 아님"
        for k in ("approval_id", "number", "run_id"):
            if not isinstance(r.get(k), str) or not r[k].strip():
                return f"{i + 1}번째 기록의 {k}가 비어 있거나 문자열이 아님"
        if r.get("state") not in ("approved", "cancelled"):
            return f"{i + 1}번째 기록의 state가 approved/cancelled가 아님({r.get('state')!r})"
        if not isinstance(r.get("snapshot"), dict):
            return f"{i + 1}번째 기록의 snapshot이 객체가 아님"
    return None


def _lock_refusal(e) -> dict:
    return {"status": "refused", "record": None,
            "reasons": [f"투자자 폴더 잠금을 제한 시간 안에 얻지 못함({e}) — 다른 발행·승인이 진행 중일 수 있음. 아무것도 바꾸지 않음, 잠시 뒤 다시 실행"],
            "message": "다른 발행·승인이 진행 중이라 처리하지 않음"}


def read_allowlist(root) -> tuple[list | None, str | None]:
    p = Path(root) / ALLOWLIST
    if not p.exists():
        return None, f"결과 발행 승인자 허용 목록 없음({p}) — {{\"approvers\": [\"이름\"]}} 형식으로 만든 뒤 다시 실행"
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        names = d.get("approvers") if isinstance(d, dict) else None
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("approvers가 이름 목록이 아님")
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return None, f"결과 발행 승인자 허용 목록을 읽을 수 없음({p}: {type(e).__name__})"
    return [n.strip() for n in names if n.strip()], None


def _allowed(root, name) -> str | None:
    names, err = read_allowlist(root)
    if err:
        return err
    if (name or "").strip() not in names:
        return f"권한 없음: '{(name or '').strip()}'은(는) 결과 발행 승인자 허용 목록에 없음"
    return None


def _write_records(base: Path, d: dict):
    atomic_write(Path(base) / RECORDS, json.dumps(d, ensure_ascii=False, indent=1))


# ============================================================ 실행 폴더 찾기
def find_base(root, fund, run_id, investor=None) -> Path | None:
    if investor:
        from .publish import base_dir
        b = base_dir(root, fund, investor.strip().lower())
        return b if (b / "runs" / run_id).is_dir() else None
    return next((d for d in sorted(Path(root, fund).glob("*")) if (d / "runs" / run_id).is_dir()), None)


def _status_path(base: Path, run_id: str) -> Path | None:
    ps = sorted((Path(base) / "runs" / run_id).glob("*/STATUS.json"))
    return ps[-1] if ps else None


def _read_json(p: Path):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ============================================================ 맞추기(기록 기준으로 표시를 고친다)
def _reconcile_locked(base: Path) -> list[str]:
    """투자자 잠금을 쥔 상태에서만 부른다. 결과 승인 기록을 기준으로 각 실행의 STATUS.json과(최신이면) latest.json의 release를 맞춘다.
    기록에 없는 승인 표시는 초안으로 되돌린다. 기록 파일을 읽을 수 없으면 아무것도 고치지 않는다."""
    from .publish import _write_atomic
    base = Path(base)
    try:
        recs = read_records(base)["records"]
    except Unreadable as e:
        return [str(e)]
    by_run = {r["run_id"]: r for r in recs if r.get("run_id")}
    lt = _read_json(base / "latest.json")
    runs = set(by_run)
    if isinstance(lt, dict) and lt.get("run_id"):
        runs.add(lt["run_id"])
    out = []
    for rid in sorted(runs):
        sp = _status_path(base, rid)
        sd = _read_json(sp) if sp else None
        rec = by_run.get(rid)
        if rec:
            want = release_of(rec)
        elif isinstance(sd, dict) and sd.get("snapshot"):
            want = draft_release(sd["snapshot"])
        else:
            want = None                                          # 예전 형식이거나 done이 아님: 표시를 새로 만들지 않음
        if isinstance(sd, dict) and sd.get("status") == "done" and want and sd.get("release") != want:
            _write_atomic(sp, json.dumps({**sd, "release": want}, ensure_ascii=False, indent=1))
            out.append(f"{rid}: STATUS.json 결과 승인 표시를 기록에 맞춤({want['state']})")
        if isinstance(lt, dict) and lt.get("run_id") == rid and lt.get("status") == "done":
            cur = lt.get("release")
            if want and cur != want:
                _write_atomic(base / "latest.json", json.dumps({**lt, "release": want}, ensure_ascii=False, indent=1))
                out.append(f"{rid}: latest.json 결과 승인 표시를 기록에 맞춤({want['state']})")
            elif not want and isinstance(cur, dict) and cur.get("state") in ("approved", "cancelled"):
                _write_atomic(base / "latest.json", json.dumps({**lt, "release": {"state": "legacy", "approval_id": None, "label": LEGACY_LABEL}},
                                                               ensure_ascii=False, indent=1))
                out.append(f"{rid}: 기록에 없는 결과 승인 표시를 지움")
    if out:
        with open(base / "recovery.log", "ab") as f:
            for m in out:
                f.write(f"{_now()}\t{m}\n".encode("utf-8"))
    return out


# ============================================================ 검사
def _checks(root, base: Path, fund, run_id, recs_err) -> tuple[list, dict | None, dict | None]:
    """승인 전 검사. 반환 (거부 사유 목록, STATUS, 스냅샷). 사유를 모두 모은다."""
    from .agent import input_manifest
    why = []
    if recs_err:
        why.append(recs_err)
    lt = _read_json(base / "latest.json")
    if not isinstance(lt, dict) or not lt.get("run_id"):
        why.append(f"최신 상태 파일을 읽을 수 없음({base / 'latest.json'}) → 어느 실행이 최신인지 확인할 수 없음")
    elif lt["run_id"] != run_id:
        why.append(f"실행 {run_id}은(는) 최신 실행이 아님(최신: {lt['run_id']}, 상태 {lt.get('status')}) → 최신 결과만 승인할 수 있음")
    sp = _status_path(base, run_id)
    sd = _read_json(sp) if sp else None
    if not isinstance(sd, dict):
        why.append(f"실행 {run_id}의 STATUS.json을 읽을 수 없음")
        return why, None, None
    if sd.get("status") != "done":
        nxt = {"awaiting_approval": "먼저 조건 승인(approve)", "needs_human": "보류·판단 보류를 해소한 뒤 다시 실행",
               "awaiting_documents": "자료를 넣은 뒤 recheck"}.get(sd.get("status"), "다시 실행")
        why.append(f"실행 {run_id}은(는) done 상태가 아님(상태 {sd.get('status')}) → 결과 발행 승인 대상이 아님. 다음 조치: {nxt}")
        return why, sd, None
    snap = sd.get("snapshot")
    if not isinstance(snap, dict):
        why.append(f"예전 형식 결과 — 스냅샷이 없어 무엇을 승인하는지 고정할 수 없음({LEGACY_LABEL}) → 다시 실행해 새 초안을 승인")
        return why, sd, None
    if snapshot_hash(snap) != sd.get("snapshot_hash") or (isinstance(lt, dict) and lt.get("run_id") == run_id
                                                             and lt.get("snapshot_hash") != sd.get("snapshot_hash")):
        why.append("스냅샷 지문 불일치(STATUS.json·latest.json·스냅샷 내용이 서로 다름)")
    d = sp.parent
    for name, h in (sd.get("files") or {}).items():
        if not (d / name).is_file() or _sha(d / name) != h:
            why.append(f"결과 파일이 발행 뒤 바뀜: {name}")
    for name, h in (snap.get("files") or {}).items():
        if (sd.get("files") or {}).get(name) != h:
            why.append(f"결과 파일 지문이 스냅샷과 다름: {name}")
    run = _read_json(d / "run.json")
    if not isinstance(run, dict):
        why.append("실행 기록(run.json)을 읽을 수 없음")
    else:
        now_core = core(run)
        diff = [k for k in CORE_KEYS if now_core.get(k) != snap.get(k)]
        if diff:
            why.append("실행 기록(run.json)이 스냅샷과 다름: " + ", ".join(diff))
    if snap.get("mode") == "scripted":
        why.append("평가 모드(스크립트 승인) 결과 — 사람이 조건을 승인하지 않았으므로 결과 발행 승인 대상이 아님")
    if not snap.get("scope_specified"):
        why.append("의뢰 범위 미지정 결과 — 어느 기간을 확정하는지 정할 수 없음 → --review-from/--review-to로 다시 실행")
    try:
        nowm = input_manifest(snap["fund_dir"])
        before = snap.get("input_manifest") or {}
        ch = ([f"추가 {k}" for k in sorted(set(nowm) - set(before))] + [f"삭제 {k}" for k in sorted(set(before) - set(nowm))]
              + [f"교체 {k}" for k in sorted(set(nowm) & set(before)) if nowm[k] != before[k]])
        if ch:
            why.append("입력 변경(계산 뒤 보고서·계약 문서가 바뀜): " + ", ".join(ch) + " → 다시 실행")
    except Exception as e:
        why.append(f"입력 폴더를 확인할 수 없음({type(e).__name__})")
    for e in snap.get("mfn_evidence") or []:
        p = Path(e.get("path") or "")
        if not p.is_file() or _sha(p) != e.get("sha256"):
            why.append(f"MFN 증빙 파일이 바뀌었거나 없음: {e.get('file')} → 다시 승인·실행")
    ca = snap.get("condition_approval") or {}
    try:
        mem = ApprovalMemory(snap["memory_dir"], scripted=snap.get("mode") == "scripted")
        rec = mem.find_id(fund, ca.get("approval_id")) if ca.get("approval_id") else None
    except Exception:
        rec = None
    if rec is None:
        why.append(f"조건 승인 기록 없음(ID {ca.get('approval_id')}, v{ca.get('version')}) — 조건 승인이 되돌려졌거나 지워짐")
    else:
        if rec.get("superseded_by") or rec.get("superseded_by_id"):
            why.append(f"조건 승인이 대체됨(v{rec.get('version')} → v{rec.get('superseded_by')}: {rec.get('superseded_reason')})")
        if rec.get("rules_version") != snap.get("rules_version"):
            why.append(f"조건 승인 기록의 규칙 버전({rec.get('rules_version')})이 스냅샷({snap.get('rules_version')})과 다름")
    if snap.get("rules_version") != RULES_VERSION:
        why.append(f"계산 규칙 버전이 바뀜(스냅샷 {snap.get('rules_version')} ≠ 현재 {RULES_VERSION}) → 다시 실행")
    if snap.get("code_fingerprint") != code_fingerprint():
        why.append("코드 지문이 바뀜(결과를 만든 프로그램과 지금 프로그램이 다름) → 다시 실행")
    return why, sd, snap


def describe(root, fund, run_id, investor=None) -> dict | None:
    """승인 전에 보여 줄 대상 요약(CLI): 실행·투자자·의뢰 범위·확인 필요 건수·조건 승인 번호·스냅샷 지문 앞자리."""
    base = find_base(root, fund, run_id, investor)
    if not base:
        return None
    sp = _status_path(base, run_id)
    sd = _read_json(sp) if sp else None
    snap = (sd or {}).get("snapshot") or {}
    sc = snap.get("scope") or {}
    return {"run_id": run_id, "investor": (sd or {}).get("investor"), "status": (sd or {}).get("status"),
            "period": f"{sc.get('period_start')}~{sc.get('period_end')}" if sc.get("period_start") else "의뢰 범위 미지정",
            "n_issues": snap.get("n_issues"), "condition": _cond_text(snap) if snap else None,
            "snapshot_hash": (sd or {}).get("snapshot_hash")}


# ============================================================ 승인·취소·조회
def approve(root, fund, run_id, approver, *, investor=None, comment="") -> dict:
    """결과 발행 승인. 투자자 잠금을 제한 시간 안에 얻지 못하면(잠금 시간 초과만) 오류 대신 거부를 돌려준다."""
    from .memory import LockTimeout
    try:
        return _approve(root, fund, run_id, approver, investor=investor, comment=comment)
    except LockTimeout as e:
        return _lock_refusal(e)


def _approve(root, fund, run_id, approver, *, investor=None, comment="") -> dict:
    from .publish import _recover_locked, _write_atomic, investor_lock
    if not run_id:
        return {"status": "refused", "reasons": ["--run-id(승인할 실행 ID)가 필요함 — 펀드 이름만으로는 승인하지 않음"], "record": None}
    base = find_base(root, fund, run_id, investor)
    if base is None:
        return {"status": "refused", "reasons": [f"{fund}에서 실행 {run_id}을(를) 찾을 수 없음"], "record": None}
    with investor_lock(base):
        _recover_locked(base, fund)
        _reconcile_locked(base)
        try:
            recs, recs_err = read_records(base), None
        except Unreadable as e:
            recs, recs_err = None, str(e)
        why, sd, snap = _checks(root, base, fund, run_id, recs_err)
        err = _allowed(root, approver)
        if err:
            why.insert(0, err)
        if recs:
            for r in recs["records"]:
                if r.get("run_id") == run_id and r.get("state") == "approved":
                    why.append(f"이미 승인됨({r['number']}, ID {r['approval_id']}) — 같은 결과를 두 번 승인하지 않음")
                elif r.get("run_id") == run_id and r.get("state") == "cancelled":
                    why.append(f"이 결과의 승인 {r['number']}은(는) 취소됨 — 취소된 결과는 다시 승인하지 않음(다시 실행해 새 초안을 승인)")
        if why:
            return {"status": "refused", "reasons": why, "record": None,
                    "message": "결과 발행 승인 거부: " + " / ".join(why)}
        n = int(recs.get("last_number") or 0) + 1
        rec = {"approval_id": uuid.uuid4().hex, "number": f"R{n}", "run_id": run_id, "fund_id": fund, "investor": sd.get("investor"),
               "approver": approver.strip(), "approved_at": _now(), "comment": comment or "", "state": "approved",
               "snapshot": snap, "snapshot_hash": sd["snapshot_hash"]}
        _write_records(base, {**recs, "last_number": n, "records": recs["records"] + [rec]})      # ③ 확정 시점
        rel = release_of(rec)
        try:
            sp = _status_path(base, run_id)
            _write_atomic(sp, json.dumps({**sd, "release": rel}, ensure_ascii=False, indent=1))           # ④
            lt = _read_json(base / "latest.json")
            _write_atomic(base / "latest.json", json.dumps({**lt, "release": rel}, ensure_ascii=False, indent=1))   # ⑤
        except Exception as e:
            return {"status": "recorded_display_pending", "reasons": [], "record": rec,
                    "message": f"승인은 기록됨({rec['number']}, ID {rec['approval_id']}) · 표시 갱신 실패({type(e).__name__}: {e}) "
                               "— 다음 feeguard 명령에서 기록에 맞춰 고침"}
        return {"status": "approved", "reasons": [], "record": rec,
                "message": f"결과 발행 승인됨 {rec['number']}(ID {rec['approval_id']}, 내부 확정 · 질의서는 여전히 발송 전 초안)"}


def cancel(root, fund, approval_id, by, reason) -> dict:
    """결과 발행 승인 취소. 잠금 시간 초과만 거부로 바꾼다."""
    from .memory import LockTimeout
    try:
        return _cancel(root, fund, approval_id, by, reason)
    except LockTimeout as e:
        return _lock_refusal(e)


def _cancel(root, fund, approval_id, by, reason) -> dict:
    from .publish import _recover_locked, _write_atomic, investor_lock
    bases = [d for d in sorted(Path(root, fund).glob("*")) if (d / RECORDS).exists()]
    for base in bases:
        with investor_lock(base):
            try:
                recs = read_records(base)
            except Unreadable as e:
                return {"status": "refused", "reasons": [str(e)]}
            hit = next((r for r in recs["records"] if r.get("approval_id") == approval_id), None)
            if hit is None:
                continue
            why = []
            err = _allowed(root, by)
            if err:
                why.append(err)
            if hit.get("state") == "cancelled":
                why.append(f"이미 취소됨({hit['number']})")
            if not (reason or "").strip():
                why.append("취소 사유가 필요함")
            if why:
                return {"status": "refused", "reasons": why}
            _recover_locked(base, fund)
            hit.update(state="cancelled", cancelled_by=by.strip(), cancelled_at=_now(), cancel_reason=reason.strip())
            _write_records(base, recs)
            try:
                _reconcile_locked(base)
            except Exception as e:
                return {"status": "cancelled", "reasons": [], "record": hit,
                        "message": f"취소는 기록됨({hit['number']}) · 표시 갱신 실패({type(e).__name__}) — 다음 feeguard 명령에서 맞춤"}
            return {"status": "cancelled", "reasons": [], "record": hit,
                    "message": f"결과 발행 승인 {hit['number']} 취소됨(기록은 지우지 않음)"}
    # 기록 파일이 손상된 폴더에 있을 수도 있다 → 손상 파일이 있으면 확인 불가로 거부
    for base in bases:
        try:
            read_records(base)
        except Unreadable as e:
            return {"status": "refused", "reasons": [str(e)]}
    return {"status": "refused", "reasons": [f"승인 ID {approval_id}을(를) 찾을 수 없음"]}


def history(root, fund, investor=None) -> dict:
    """결과 승인 기록 조회(읽기 전용). 하나라도 읽을 수 없으면 readable=False와 '승인 여부 확인 불가'."""
    from .publish import base_dir
    bases = [base_dir(root, fund, investor.strip().lower())] if investor else \
        [d for d in sorted(Path(root, fund).glob("*")) if d.is_dir() and (d / "runs").is_dir()]
    out, bad = [], []
    for b in bases:
        try:
            out += read_records(b)["records"]
        except Unreadable as e:
            bad.append(str(e))
    return {"readable": not bad, "records": out, "message": " / ".join(bad) if bad else f"결과 승인 기록 {len(out)}건"}
