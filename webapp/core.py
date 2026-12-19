"""FeeGuard 웹 화면 — 처리 코드 (streamlit을 쓰지 않는다. 시험은 .venv_check로 돌린다).

계산·판독·승인 규칙은 모두 feeguard.runner(start·resume·recheck)가 한다. 이 파일은 그 앞뒤만 맡는다.
  · 방문자 공간(spaces/<무작위 ID>)과 작업 폴더(jobs/<무작위 ID>)를 나눈다 — 입력·db_path·memory_dir가 작업마다 따로.
    "새로 시작"하면 새 작업 폴더라 조건 승인이 재사용되지 않고 승인 화면이 매번 나온다.
  · 준비된 합성 사례(시연 세 장면 + F07)를 docs/verification/v34/after/demo_1_2.py와 같은 조작으로 만든다.
  · runner를 부르기 전에 입력을 검사한다(실행 번호가 이 작업의 최신 번호인지, 의뢰 기간, 투자자, MFN 근거 파일).
  · 같은 요청은 한 번만 실행한다(작업 폴더 잠금 + 1회용 번호). 잠금은 오류가 나도 finally에서 풀고, 10분 넘은 잠금은 끝난 것으로 본다.
  · 결과를 화면용 값으로 정리한다. 엔진 문구의 'python -m feeguard …' 명령과 서버 경로는 웹 버튼 안내·파일 이름으로 바꾼다.
  · 오래 쉰 공간과 agent.RUNTIME에 쌓인 실행 자료를 지운다.
투자자는 환경 변수가 아니라 runner의 investor 인자로만 넘긴다(이 파일은 환경 변수를 쓰지 않는다).
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from feeguard import agent, runner                      # noqa: E402
from feeguard.agent import review_period_problems       # noqa: E402
from feeguard.crosscheck import STATUS_KO as CC_STATUS_KO   # noqa: E402
from feeguard.docs import read_document                  # noqa: E402
from feeguard.evidence import carry_dates, carry_evidence, ko_line, quarter_evidence  # noqa: E402
from feeguard.synth import LP_NAME, _pdf, generate, write_mfn_evidence   # noqa: E402
from feeguard.terms import FIELD_KO                      # noqa: E402
from webapp import claude_read                           # noqa: E402  W: Claude로 읽기(키는 claude_read만 다룸)
from webapp import plain                                 # noqa: E402  쉬운 말 안내(16개 펀드 설명)
from webapp.display import reader_label                  # noqa: E402

DEFAULT_BASE = Path(tempfile.gettempdir()) / "feeguard_web"
MAX_SPACES = 20                 # 동시에 두는 방문자 공간 수. 차면 실행 중이 아닌 가장 오래 쉰 공간부터 지운다(새 방문자를 막지 않음)
IDLE_SECONDS = 3600             # 이보다 오래 쉰 공간은 새 공간을 만들 때 함께 지운다
LOCK_STALE_SECONDS = 600        # 이보다 오래된 실행 잠금은 끝난 것으로 본다(한 번 실행은 보통 몇 초)
ANNUAL = ("2026-01-01", "2026-12-31")
CLASS_A, CLASS_B = "North LP (Class A)", "North LP (Class B)"
DONE_LABEL = "결과 초안 · 조건만 승인됨 · 결과 발행 승인 전"
GONE_MESSAGE = "작업 공간이 정리되었습니다(오래 쉬었거나 방문자가 많아 자리를 비움). [다시 시작]을 눌러 주세요."

CASES = {
    "scene1": {"title": "장면 1 · B의 보고서에 A 전용 서신을 넣은 경우", "fund": "F07", "investor": CLASS_B, "period": ANNUAL,
               "letter_to": CLASS_A, "stmt": CLASS_B,
               "about": "Class B 투자자의 분기 보고서에 Class A 앞으로 된 사이드레터를 넣었습니다. 이 서신을 B에게 적용하는지 봅니다."},
    "scene2": {"title": "장면 2 · B 전용 서신으로 교체한 경우", "fund": "F07", "investor": CLASS_B, "period": ANNUAL,
               "letter_to": CLASS_B, "stmt": CLASS_B,
               "about": "장면 1의 사이드레터 수신인을 Class B로 바꿨습니다. 이번에는 서신 요율이 적용돼야 합니다."},
    "scene3": {"title": "장면 3 · 연간 의뢰에서 Q4가 누락된 경우", "fund": "F12", "investor": LP_NAME, "period": ANNUAL, "drop": "2026Q4",
               "about": "2026년 연간 검토를 의뢰했는데 4분기 보고서가 없습니다. 받은 분기만으로 완료하지 않는지 봅니다."},
    "f07": {"title": "F07 기본 사례", "fund": "F07", "investor": LP_NAME, "period": ANNUAL,
            "about": "합성 펀드 F07을 그대로 연간 검토합니다(사이드레터 수신인 = 검토 대상 투자자)."},
    "f13": {"title": "F13 · 표 형식 계약서(성과보수 과다 청구)", "fund": "F13", "investor": LP_NAME, "period": ANNUAL,
            "about": "계약서가 표 형식입니다. 규칙 판독으로는 표를 읽지 못해 사람 검토로 멈추고, Claude로 읽으면 끝까지 갑니다."},
}
CASE_ORDER = ["scene1", "scene2", "scene3", "f07", "f13"]
# 합성 펀드 16개 전체(F01~F16)를 그대로 연간 검토하는 사례. 화면의 '16개 펀드 전체에서 고르기'에서 쓴다(위 시연 장면 순서에는 넣지 않음).
FUND_IDS = [f"F{i:02d}" for i in range(1, 17)]
for _fid in FUND_IDS:
    CASES[f"fund_{_fid}"] = {"title": plain.fund_title(_fid), "fund": _fid, "investor": LP_NAME, "period": ANNUAL,
                             "about": plain.fund_about(_fid)}
READERS = ("rules", "claude")

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX12 = re.compile(r"^[0-9a-f]{12}$")
_seed_lock = threading.Lock()
_example_lock = threading.Lock()

# 업로드 검사 기준
UPLOAD_FOLDER = "upload"        # 업로드 작업의 입력 폴더 이름(펀드 ID와 무관하게 고정 → 펀드 이름으로 다른 폴더에 접근할 수 없음)
UPLOAD_KINDS = {"documents": ("계약 문서", 10), "statements": ("분기 보고서", 12), "evidence": ("MFN 근거 자료", 5)}
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_SPACE_BYTES = 20 * 1024 * 1024
MAX_NAME_LEN = 80
_NAME_OK = re.compile(r"^[\w\- ().]+$")          # 글자(한글 포함)·숫자·_·-·공백·괄호·점
_FUND_ID_OK = re.compile(r"^[A-Za-z0-9_\-]{1,20}$")


class WebError(Exception):
    """화면에 그대로 보여 줄 안내(쉬운 한국어)."""


class SpaceGone(WebError):
    pass


class Busy(WebError):
    pass


# ============================================================ 파일 도우미
def _write_json(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(json.dumps(obj, ensure_ascii=False, indent=1, default=str).encode("utf-8"))
    os.replace(tmp, p)


def _read_json(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ============================================================ 합성 원본(서버에서 한 번만 만든다)
def seed_funds(base=DEFAULT_BASE) -> Path:
    """합성 시드 7 자료. 처음 부를 때 만들고 이후에는 읽기 전용 원본으로 쓴다(작업 폴더에는 복사본만)."""
    d = Path(base) / "_seed7"
    with _seed_lock:
        if not (d / "ready.json").exists():
            shutil.rmtree(d, ignore_errors=True)
            generate(d / "data", seed=7)
            _write_json(d / "ready.json", {"seed": 7, "made": time.strftime("%Y-%m-%dT%H:%M:%S")})
    return d / "data" / "funds"


def _change(fund_dir: Path, rel: str, old: str, new: str):
    """합성 문서의 글자를 바꾸고 PDF를 다시 만든다(demo_1_2.py의 Case.change와 같은 조작)."""
    p = Path(fund_dir) / (rel + ".txt")
    t = p.read_text(encoding="utf-8").replace(old, new)
    p.write_text(t, encoding="utf-8")
    _pdf(t, p.with_suffix(".pdf"))


# ============================================================ 방문자 공간
def _spaces(base) -> Path:
    return Path(base) / "spaces"


def new_space(base=DEFAULT_BASE) -> str:
    """첫 실행·첫 업로드 때 부른다. 자리가 없으면 실행 중이 아닌 가장 오래 쉰 공간부터 지운다."""
    sweep(base, reserve=1)
    sid = uuid.uuid4().hex
    d = _spaces(base) / sid
    (d / "jobs").mkdir(parents=True)
    now = time.time()
    _write_json(d / "space.json", {"created": now, "last": now, "uploaded_bytes": 0})
    return sid


def space_dir(base, sid) -> Path:
    if not isinstance(sid, str) or not _HEX32.match(sid):
        raise SpaceGone(GONE_MESSAGE)
    d = _spaces(base) / sid
    if not (d / "space.json").is_file():
        raise SpaceGone(GONE_MESSAGE)
    return d


def _touch(d: Path):
    sp = _read_json(d / "space.json", {}) or {}
    sp["last"] = time.time()
    _write_json(d / "space.json", sp)


def _last_seen(d: Path) -> float:
    sp = _read_json(d / "space.json")
    if isinstance(sp, dict) and isinstance(sp.get("last"), (int, float)):
        return float(sp["last"])
    try:
        return d.stat().st_mtime
    except OSError:
        return 0.0


def _space_busy(d: Path, now=None) -> bool:
    return any(_lock_active(j / ".busy", now) for j in (d / "jobs").glob("*") if j.is_dir())


def _forget_runs(d: Path, keep_job: str | None = None):
    """이 공간(또는 keep_job을 뺀 작업들)의 실행 자료를 agent.RUNTIME에서 지운다."""
    for jf in (d / "jobs").glob("*/job.json"):
        if keep_job and jf.parent.name == keep_job:
            continue
        for rid in (_read_json(jf, {}) or {}).get("runs") or []:
            agent.RUNTIME.pop(rid, None)


def _remove_space(d: Path):
    _forget_runs(d)
    shutil.rmtree(d, ignore_errors=True)


def sweep(base=DEFAULT_BASE, reserve: int = 0, now: float | None = None) -> list[str]:
    """정리: ① IDLE_SECONDS 넘게 쉰 공간 ② 그래도 (공간 수 + reserve)가 MAX_SPACES를 넘으면 가장 오래 쉰 공간부터.
    실행 중인 공간(10분 안의 잠금이 있는 공간)은 지우지 않는다. 반환: 지운 공간 ID."""
    now = time.time() if now is None else now
    root = _spaces(base)
    if not root.is_dir():
        return []
    removed = []
    spaces = [d for d in root.iterdir() if d.is_dir() and _HEX32.match(d.name)]
    alive = []
    for d in spaces:
        if now - _last_seen(d) > IDLE_SECONDS and not _space_busy(d, now):
            _remove_space(d)
            removed.append(d.name)
        else:
            alive.append(d)
    for d in sorted(alive, key=_last_seen):
        if len(alive) + reserve <= MAX_SPACES:
            break
        if _space_busy(d, now):
            continue
        _remove_space(d)
        alive.remove(d)
        removed.append(d.name)
    return removed


def delete_space(base, sid):
    """'내 작업 지우기'. 실행 중이면 지우지 않는다."""
    d = space_dir(base, sid)
    if _space_busy(d):
        raise Busy("실행 중인 작업이 있어 지금은 지울 수 없습니다. 끝난 뒤 다시 눌러 주세요.")
    _remove_space(d)


# ============================================================ 작업 폴더
def new_job(base, sid, case: str | None = None, reader: str = "rules") -> str:
    """'새로 시작': 새 작업 폴더(입력·ck.sqlite·mem). 준비된 사례면 합성 원본을 복사해 장면대로 바꾼다.
    reader: 읽기 방식(rules = 규칙 판독, claude = Claude로 읽기). 작업마다 고정한다."""
    d = space_dir(base, sid)
    if case is not None and case not in CASES:
        raise WebError("알 수 없는 준비된 사례입니다.")
    if reader not in READERS:
        raise WebError("읽기 방식을 골라 주세요.")
    _touch(d)
    jid = uuid.uuid4().hex[:12]
    _forget_runs(d)                                     # 이전 작업의 실행 자료는 더 쓰지 않는다
    jd = d / "jobs" / jid
    (jd / "fund").mkdir(parents=True)
    job = {"id": jid, "case": case, "fund_id": None, "folder": None, "investor": None, "period": None, "amendments": None,
           "runs": [], "current": None, "tokens": [], "inputs_changed": False, "created": time.time(), "reader": reader}
    if case is None:                                    # 업로드 작업: 고정 이름 폴더에 받는다
        job["folder"] = UPLOAD_FOLDER
        for sub in UPLOAD_KINDS:
            (jd / "fund" / UPLOAD_FOLDER / sub).mkdir(parents=True)
    if case:
        c = CASES[case]
        dst = jd / "fund" / c["fund"]
        shutil.copytree(seed_funds(base) / c["fund"], dst)
        if c.get("letter_to"):
            _change(dst, "documents/03_Side_Letter", LP_NAME, c["letter_to"])
        if c.get("stmt"):
            for i in range(1, 5):
                _change(dst, f"statements/2026Q{i}", LP_NAME, c["stmt"])
        if c.get("drop"):
            for p in (dst / "statements").glob(f"{c['drop']}.*"):
                p.unlink()
        job.update(fund_id=c["fund"], investor=c["investor"], period=list(c["period"]))
    _write_json(jd / "job.json", job)
    return jid


def job_dir(base, sid, jid) -> Path:
    d = space_dir(base, sid)
    if not isinstance(jid, str) or not _HEX12.match(jid) or not (d / "jobs" / jid / "job.json").is_file():
        raise SpaceGone(GONE_MESSAGE)
    return d / "jobs" / jid


def new_job_from(base, sid, src_jid) -> str:
    """'입력 고쳐 새 작업으로 시작': 올린 파일을 다시 올리지 않고 새 작업 폴더로 복사한다(실행 기록·승인 기록은 복사하지 않음).
    업로드 작업에서만 쓴다(준비된 사례는 투자자·기간이 고정이라 [이 사례로 새로 시작]을 쓴다)."""
    src = job_dir(base, sid, src_jid)
    sj = _read_json(src / "job.json") or {}
    if sj.get("case") is not None:
        raise WebError("준비된 사례는 투자자·의뢰 기간이 고정입니다. [이 사례로 새로 시작]을 눌러 주세요.")
    jid = new_job(base, sid, None, reader=sj.get("reader") or "rules")      # 읽기 방식은 원래 작업 그대로
    jd = job_dir(base, sid, jid)
    shutil.rmtree(jd / "fund" / UPLOAD_FOLDER)
    shutil.copytree(src / "fund" / UPLOAD_FOLDER, jd / "fund" / UPLOAD_FOLDER)
    # 복사한 파일도 방문자 전체 용량에 센다(복사본을 빼서 용량을 되돌려 받는 일이 없게)
    copied = sum(p.stat().st_size for p in (jd / "fund" / UPLOAD_FOLDER).rglob("*") if p.is_file())
    sd = space_dir(base, sid)
    sp = _read_json(sd / "space.json", {}) or {}
    sp["uploaded_bytes"] = int(sp.get("uploaded_bytes") or 0) + copied
    _write_json(sd / "space.json", sp)
    job = _read_json(jd / "job.json")
    job.update(fund_id=sj.get("fund_id"), investor=sj.get("investor"), period=sj.get("period"), amendments=sj.get("amendments"))
    _write_json(jd / "job.json", job)
    return jid


def _fund_dir(jd: Path, job: dict) -> Path:
    return jd / "fund" / (job.get("folder") or job["fund_id"])


def list_evidence(jd: Path, job: dict) -> list[str]:
    """이 작업 폴더에 올린 MFN 근거 파일 이름(다른 작업·다른 방문자의 파일은 보이지 않음)."""
    if not (job.get("folder") or job.get("fund_id")):
        return []
    ev = _fund_dir(jd, job) / "evidence"
    return sorted(p.name for p in ev.glob("*") if p.is_file() and p.suffix.lower() in (".pdf", ".txt")) if ev.is_dir() else []


# ============================================================ 실행 잠금(한 번만 실행)
def _lock_active(p: Path, now=None) -> bool:
    """잠금 파일의 시각(내용)이 10분 안이면 실행 중. 만든 직후 시각을 쓰기 전(내용이 비어 있음)이거나 내용을 읽을 수 없으면
    파일 수정 시각(mtime)으로 판단한다 — 빈 내용을 0으로 읽으면 방금 만든 잠금을 '오래된 잠금'으로 보고 지우게 된다."""
    now = time.time() if now is None else now
    try:
        raw = p.read_text(encoding="utf-8").strip()
    except OSError:
        raw = None
    try:
        t = float(raw) if raw else None
    except ValueError:
        t = None
    if t is None:
        try:
            t = p.stat().st_mtime
        except OSError:
            return False                                  # 잠금 파일이 없음
    return now - t < LOCK_STALE_SECONDS


@contextmanager
def _job_lock(jd: Path):
    p = jd / ".busy"
    for attempt in (1, 2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_active(p) or attempt == 2:
                raise Busy("이 작업은 지금 실행 중입니다. 끝날 때까지 기다려 주세요.") from None
            p.unlink(missing_ok=True)                 # 10분 넘은 잠금 = 끝난 것으로 보고 치운다
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(time.time()))
        break
    try:
        yield
    finally:
        p.unlink(missing_ok=True)


def is_running(base, sid, jid) -> bool:
    return _lock_active(job_dir(base, sid, jid) / ".busy")


def new_token() -> str:
    return uuid.uuid4().hex


def run_action(base, sid, jid, token: str, action: str, progress=None, **kw) -> dict:
    """화면 버튼 하나 = 요청 하나. 같은 1회용 번호의 요청은 한 번만 실행한다(두 번 눌러도, 다른 탭에서 눌러도).
    반환 {"repeat": bool, "message": str}. 안내할 문제는 WebError로 알린다.
    progress: Claude로 읽기 작업에서 '지금 무엇을 읽는 중인지' 알릴 함수(규칙 판독 작업에서는 불리지 않음)."""
    if action in _PROGRESS_ACTIONS:
        kw["progress"] = progress
    jd = job_dir(base, sid, jid)
    if not isinstance(token, str) or not _HEX32.match(token):
        raise WebError("요청 번호가 올바르지 않습니다. 화면을 새로 불러와 주세요.")
    if action not in _ACTIONS:
        raise WebError("알 수 없는 요청입니다.")
    _touch(jd.parent.parent)
    with _job_lock(jd):
        job = _read_json(jd / "job.json")
        if token in job["tokens"]:
            return {"repeat": True, "message": "같은 요청은 이미 처리했습니다."}
        job["tokens"].append(token)
        _write_json(jd / "job.json", job)               # 먼저 기록: 실행 중 오류가 나도 같은 요청을 다시 실행하지 않는다
        try:
            msg = _ACTIONS[action](Path(base), jd, job, **kw)
        except WebError:
            raise
        except Exception as e:                           # 엔진 오류는 서버 경로 없이 종류만 알린다
            raise WebError(f"실행 중 오류가 났습니다({type(e).__name__}). 입력 문서를 확인한 뒤 새로 시작해 주세요.") from e
        finally:
            _write_json(jd / "job.json", job)
    return {"repeat": False, "message": msg}


# ============================================================ 요청 처리(모두 runner를 부른다)
def _paths(jd: Path):
    return {"db_path": jd / "ck.sqlite", "memory_dir": jd / "mem"}


def clean_investor(v) -> str:
    v = " ".join(str(v or "").split())
    if not v:
        raise WebError("투자자 이름을 입력해 주세요.")
    if len(v) > 200:
        raise WebError("투자자 이름은 200자 이내로 입력해 주세요.")
    return v


def clean_period(frm, to) -> list[str]:
    frm, to = str(frm or "").strip(), str(to or "").strip()
    if not frm or not to:
        raise WebError("의뢰 기간의 시작일과 종료일을 모두 입력해 주세요(예: 2026-01-01 ~ 2026-12-31).")
    bad = review_period_problems((frm, to))
    if bad:
        raise WebError("의뢰 기간 입력 오류: " + "; ".join(bad) + " → 의뢰 기간 칸을 고쳐 주세요.")
    return [frm, to]


def _record(jd: Path, job: dict, st: dict, pend) -> str:
    """runner가 돌려준 결과를 작업 폴더에 저장하고 현재 실행 번호를 바꾼다(승인 대기 중 입력이 바뀌면 새 번호)."""
    rid = st.get("run_id")
    if rid:
        if rid not in job["runs"]:
            job["runs"].append(rid)
        job["current"] = rid
    job["inputs_changed"] = False                       # 이 결과는 지금 폴더의 자료로 검사한 것
    _write_json(jd / "result.json", {"state": st, "pending": pend, "saved": time.time()})
    return _status_message(st, pend)


def _status_message(st, pend) -> str:
    if pend:
        return "승인 대기: 조건표와 근거를 확인하고 결정해 주세요."
    return {"done": f"완료 — {DONE_LABEL}", "awaiting_documents": "자료 대기: 필요한 자료를 넣은 뒤 다시 검사해 주세요.",
            "rejected": "반려됨"}.get(st.get("status"), f"상태: {status_label(st.get('status'), None)}")   # 영어 상태 이름을 보이지 않음


def _act_start(base, jd, job, investor=None, period_from=None, period_to=None, amendments=None, progress=None):
    if job["runs"] or job.get("claude_hold"):
        raise WebError("이 작업은 이미 실행했습니다. 처음부터 다시 하려면 [새로 시작]을 눌러 주세요.")
    if job.get("case"):                                  # 준비된 사례: 투자자·기간은 사례에 고정
        inv, period = job["investor"], list(job["period"])
    else:
        inv, period = clean_investor(investor), clean_period(period_from, period_to)
        fd = _fund_dir(jd, job)
        if not agent.input_files(fd, "documents") or not agent.input_files(fd, "statements"):
            raise WebError("계약 문서와 분기 보고서를 먼저 올려 주세요(둘 다 1개 이상).")
        job["fund_id"] = job.get("fund_id") or detect_fund_id(fd)
    amend = " ".join(str(amendments or "").split())[:500] or None
    ex = None
    if job.get("reader") == "claude":                   # 호출 전 검사: 키 → 이 방문 횟수 → 문서 크기 → 서버 하루 횟수(여기서 1회 셈)
        _claude_key_or_stop()
        _claude_session_or_stop(jd)
        _claude_docs_or_stop(jd, job)
        _claude_reserve(base, jd)
        ex = claude_read.new_extractor(base, progress)
        job["claude_model"] = ex.model
    job.update(investor=inv, period=period, amendments=amend, run_fund_id=job["fund_id"])   # 실행할 때의 펀드 ID를 남긴다
    if ex is None:
        rid, st, pend = runner.start(job["fund_id"], _fund_dir(jd, job), mode="interactive", investor=inv,
                                     review_period=tuple(period), amendments_check=amend, **_paths(jd))
        return _record(jd, job, st, pend)
    try:
        rid, st, pend = runner.start(job["fund_id"], _fund_dir(jd, job), mode="interactive", investor=inv, extractor=ex,
                                     review_period=tuple(period), amendments_check=amend, **_paths(jd))
    except Exception as e:                              # LPA 판독 실패·시간 초과·형식 오류·상한 → 보류(규칙 결과로 바꾸지 않음)
        return _claude_hold(jd, job, e, ex)
    job["claude_calls"] = ex.client.calls
    _say(progress, "끝 — 결과를 화면에 그립니다(계산은 승인 뒤 Python이 합니다)")
    return _record(jd, job, st, pend)


# ============================================================ W: Claude로 읽기(키·호출 감싸기는 claude_read.py)
CLAUDE_HOLD_LABEL = "Claude 판독 보류(계산하지 않음)"
CLAUDE_HOLD_NEXT = ("Claude 판독을 받지 못해 계산하지 않았습니다. 규칙 판독 결과로 자동으로 바꾸지 않습니다 → "
                    "[규칙 판독으로 다시 실행]을 누르거나, 남은 횟수가 있으면 [Claude로 다시 시도]를 누르세요.")
LIMIT_HINT = " → 규칙 판독으로 해 보거나, 아래 '저장된 실제 호출 결과'(합성 16개 펀드 실제 호출 기록)를 보세요."


def _say(progress, msg):
    if progress:
        try:
            progress(msg)
        except Exception:
            pass


def _claude_key_or_stop():
    s = claude_read.status()
    if not s["ok"]:
        raise WebError(s["reason"])


def _space_runs(space: Path) -> int:
    return int((_read_json(space / "space.json", {}) or {}).get("claude_runs") or 0)


def _claude_session_or_stop(jd: Path):
    if _space_runs(jd.parent.parent) >= claude_read.SESSION_RUNS:
        raise WebError(f"이 방문에서 쓸 수 있는 Claude 실행 {claude_read.SESSION_RUNS}회를 다 썼습니다" + LIMIT_HINT)


def _claude_docs_or_stop(jd: Path, job: dict):
    """Claude 경로 문서 상한(규칙 판독에는 적용하지 않음). 걸리면 호출 전에 멈추고 횟수에 세지 않는다."""
    files = agent.input_files(_fund_dir(jd, job), "documents")
    if len(files) > claude_read.MAX_DOCS:
        raise WebError(f"Claude로 읽기는 계약 문서 {claude_read.MAX_DOCS}개까지입니다(지금 {len(files)}개) → 규칙 판독으로 실행하거나 문서를 줄여 주세요.")
    for p in files:
        d = read_document(p)
        if d.pages > claude_read.MAX_PAGES:
            raise WebError(f"Claude로 읽기는 문서당 {claude_read.MAX_PAGES}쪽까지입니다({p.stem}: {d.pages}쪽) → 규칙 판독으로 실행해 주세요.")
        if len(d.text) > claude_read.MAX_CHARS:
            raise WebError(f"Claude로 읽기는 문서당 {claude_read.MAX_CHARS:,}자까지입니다({p.stem}: {len(d.text):,}자) → 규칙 판독으로 실행해 주세요.")


def _claude_reserve(base, jd: Path):
    """서버 하루 횟수 1회 + 이 방문 횟수 1회(호출 전에 센다)."""
    try:
        claude_read.reserve_run(base)
    except claude_read.ClaudeFailed as e:
        raise WebError(str(e) + LIMIT_HINT) from None
    space = jd.parent.parent
    sp = _read_json(space / "space.json", {}) or {}
    sp["claude_runs"] = int(sp.get("claude_runs") or 0) + 1
    _write_json(space / "space.json", sp)


def _claude_hold(jd: Path, job: dict, e: Exception, ex) -> str:
    reason = claude_read.redact(claude_read.failure_reason(e))
    job["claude_hold"], job["claude_calls"] = reason, getattr(ex.client, "calls", None)
    _write_json(jd / "result.json", {"state": {}, "pending": None, "claude_hold": reason, "saved": time.time()})
    return f"상태: {CLAUDE_HOLD_LABEL} — {reason}. 규칙 판독 결과로 바꾸지 않았습니다."


def _claude_for_existing(base, jd: Path, job: dict, progress, count_run: bool):
    """같은 작업의 다시 검사·승인 재개: 제품이 이 실행의 추출기를 다시 쓸 때 Meter가 끼워진 추출기를 쓰게 한다.
    다시 검사(count_run)는 Claude를 다시 부르므로 횟수에 센다. 승인 재개는 보통 Claude를 부르지 않는다(키가 없으면 끼우지 않음)."""
    if job.get("reader") != "claude":
        return None
    if count_run:
        _claude_key_or_stop()
        _claude_session_or_stop(jd)
        _claude_docs_or_stop(jd, job)
        _claude_reserve(base, jd)
    elif not claude_read.status()["ok"]:
        return None
    ex = claude_read.new_extractor(base, progress)
    if job.get("current"):
        agent.RUNTIME.setdefault(job["current"], {})["extractor"] = ex
    return ex


def claude_status(base, sid=None) -> dict:
    """화면의 읽기 방식 선택지: 쓸 수 있는지, 아니면 이유, 남은 횟수."""
    s = claude_read.status()
    day = claude_read.day_left(base)
    used = 0
    if sid:
        try:
            used = _space_runs(space_dir(base, sid))
        except SpaceGone:
            used = 0
    left = max(0, claude_read.SESSION_RUNS - used)
    reason = s["reason"]
    if not reason and left <= 0:
        reason = f"이 방문에서 쓸 수 있는 Claude 실행 {claude_read.SESSION_RUNS}회를 다 썼습니다" + LIMIT_HINT
    if not reason and (day["runs"] <= 0 or day["calls"] <= 0):
        reason = "오늘 서버의 Claude 실행·호출 상한을 다 썼습니다" + LIMIT_HINT
    return {"ok": not reason, "reason": reason, "model_label": s["model_label"], "session_left": left,
            "session_max": claude_read.SESSION_RUNS, "day_runs_left": day["runs"], "day_runs_max": claude_read.DAY_RUNS}


def retry_job(base, sid, jid, reader: str):
    """'규칙 판독으로 다시 실행' / 'Claude로 다시 시도': 같은 사례(또는 같은 업로드 파일)로 새 작업을 만든다(지금 작업은 그대로 둠).
    반환 (새 작업 ID, start에 넘길 입력)."""
    if reader not in READERS:
        raise WebError("읽기 방식을 골라 주세요.")
    src = job_dir(base, sid, jid)
    sj = _read_json(src / "job.json") or {}
    if sj.get("case"):
        return new_job(base, sid, sj["case"], reader=reader), {}
    new = new_job_from(base, sid, jid)
    jd = job_dir(base, sid, new)
    job = _read_json(jd / "job.json")
    job["reader"] = reader
    _write_json(jd / "job.json", job)
    per = sj.get("period") or [None, None]
    return new, {"investor": sj.get("investor"), "period_from": per[0], "period_to": per[1], "amendments": sj.get("amendments")}


B_DIR = ROOT / "docs" / "verification" / "b_live" / "live"


def _md_section(md: str, title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}.*?$(.*?)(?=^## |\Z)", md, re.M | re.S)
    return m.group(1).strip() if m else ""


def saved_live() -> dict:
    """B(2026-12-18) 저장된 실제 호출 결과: 지표 표·F13 장면 설명·F13 Opus 내부 메모·영문 질의서 초안(읽기 전용 파일)."""
    def rd(p):
        try:
            return (B_DIR / p).read_text(encoding="utf-8")
        except OSError:
            return ""
    md = rd("results.md")
    return {"metrics_md": _md_section(md, "지표"), "f13_md": _md_section(md, "F13 장면"),
            "review_md": rd("live/F13_scene/claude-opus-5-5/review.md"), "letter_md": rd("live/F13_scene/claude-opus-5-5/letter_draft.md")}


def fund_changed(job) -> bool:
    """실행 뒤 계약서를 올리거나 빼서 펀드 ID가 바뀌었는지(예: UPLOAD → F07). 바뀌면 같은 작업으로 이어서 검사할 수 없다
    (엔진은 펀드 ID로 최신 실행을 찾는다)."""
    return bool(job.get("runs")) and bool(job.get("run_fund_id")) and job.get("fund_id") != job["run_fund_id"]


def fund_changed_message(job) -> str:
    return (f"실행 뒤 계약서가 바뀌어 펀드 ID가 {job.get('run_fund_id')}에서 {job.get('fund_id')}(으)로 바뀌었습니다. "
            "이 작업으로는 이어서 검사할 수 없습니다 → [같은 파일로 새 작업 시작]을 눌러 주세요.")


def _check_fund_same(job):
    if fund_changed(job):
        raise WebError(fund_changed_message(job))


def _check_run_id(job, run_id):
    if run_id not in job["runs"]:
        raise WebError("이 실행 번호는 이 작업의 것이 아닙니다 → 처리하지 않았습니다.")
    if run_id != job["current"]:
        raise WebError("이미 새 실행으로 바뀐 승인 요청입니다. 화면의 최신 승인 요청에 다시 결정해 주세요.")


def build_decision(jd: Path, job: dict, d: dict) -> dict:
    """화면 입력 → runner.resume에 넘길 결정(CLI approve와 같은 형식). 값의 옳고 그름은 엔진이 판단한다.
    웹에서 막는 것: 결정 종류, 승인자 이름, 알 수 없는 조건 이름, MFN 근거를 올린 파일 목록 밖에서 고르는 것."""
    if not isinstance(d, dict):
        raise WebError("결정 내용이 올바르지 않습니다.")
    kind = d.get("decision")
    if kind not in ("approve", "hold", "reject"):
        raise WebError("승인·보류·반려 중 하나를 골라 주세요.")
    approver = " ".join(str(d.get("approver") or "").split())
    if not approver or len(approver) > 60:
        raise WebError("승인자 이름을 입력해 주세요(60자 이내).")
    comment = str(d.get("comment") or "")[:1000]
    if kind == "reject":
        return {"decision": "reject", "approver": approver, "comment": comment}
    if kind == "hold":
        qs = [str(q).strip()[:500] for q in d.get("questions") or [] if str(q).strip()][:10]
        return {"decision": "hold", "approver": approver, "comment": comment, "questions": qs}
    edits = []
    for e in d.get("edits") or []:
        f = e.get("field")
        if f not in FIELD_KO:
            raise WebError("수정할 조건을 목록에서 골라 주세요.")
        ed = {"field": f, "value": str(e.get("value") or "").strip()[:60], "reason": str(e.get("reason") or "").strip()[:500],
              "confirmed": bool(e.get("confirmed"))}
        if str(e.get("from") or "").strip():
            ed["from"] = str(e["from"]).strip()[:10]
        edits.append(ed)
    res = []
    files = list_evidence(jd, job)
    for r in d.get("resolutions") or []:
        iid = str(r.get("issue_id") or "")
        if "mfn_exercised" in r:
            ex = r.get("mfn_exercised")
            if ex not in ("yes", "no"):
                raise WebError("MFN 행사 여부(행사함/행사 안 함)를 골라 주세요.")
            ev = r.get("evidence") or {}
            name = ev.get("file")
            if name not in files:
                raise WebError("MFN 근거 파일은 이 작업에 올린 파일 목록에서 골라야 합니다.")
            page = ev.get("page")
            page = int(page) if str(page or "").strip().isdigit() else None
            res.append({"issue_id": iid, "mfn_exercised": ex,
                        "evidence": {"file": f"evidence/{name}", "page": page,
                                     "section": (str(ev.get("section") or "").strip()[:40] or None),
                                     "quote": str(ev.get("quote") or "").strip()[:1000]}})
        else:
            res.append({"issue_id": iid, "note": str(r.get("note") or "").strip()[:1000]})
    return {"decision": "approve", "approver": approver, "edits": edits, "resolutions": res, "comment": comment}


def _act_decide(base, jd, job, run_id=None, decision=None, progress=None):
    _check_run_id(job, run_id)
    last = _read_json(jd / "result.json") or {}
    if not last.get("pending"):
        raise WebError("지금은 승인 대기 중인 요청이 없습니다.")
    _check_fund_same(job)
    dec = build_decision(jd, job, decision)
    _claude_for_existing(base, jd, job, progress, count_run=False)
    st, pend = runner.resume(run_id, dec, _paths(jd)["db_path"])
    if str(st.get("stop_reason") or "").startswith("승인 거부"):
        # 엔진이 거부한 결정(최신 실행이 아님 등): 결과를 덮어쓰지 않고 이유만 알린다
        raise WebError(clean_text(st["stop_reason"], jd))
    return _record(jd, job, st, pend)


def _act_recheck(base, jd, job, progress=None):
    """'자료 추가 후 다시 검사': 같은 작업 폴더·같은 의뢰 범위. 자료 대기면 recheck, 보류·중단·반려면 같은 범위로 다시 실행."""
    last = _read_json(jd / "result.json") or {}
    st0 = last.get("state") or {}
    if not job["runs"]:
        raise WebError("아직 실행하지 않았습니다. [실행]을 먼저 눌러 주세요.")
    if last.get("pending"):
        raise WebError("승인 대기 중입니다. 승인·보류·반려 중 하나를 먼저 골라 주세요.")
    status = st0.get("status")
    if status == "done":
        raise WebError("이미 완료된 결과입니다. 다시 하려면 [새로 시작]을 눌러 주세요.")
    _check_fund_same(job)                                # 펀드 ID가 바뀌었으면 엔진을 부르지 않는다
    ex = _claude_for_existing(base, jd, job, progress, count_run=True)
    extra = {"extractor": ex} if ex is not None else {}
    try:
        if status == "awaiting_documents":
            rid, st, pend = runner.recheck(job["fund_id"], investor=job["investor"], db_path=_paths(jd)["db_path"])
        else:
            rid, st, pend = runner.start(job["fund_id"], _fund_dir(jd, job), mode="interactive", investor=job["investor"],
                                         review_period=tuple(job["period"]), amendments_check=job.get("amendments"),
                                         supersedes=job["current"], revision=int(st0.get("revision") or 1) + 1,
                                         why="이 보류·중단·반려로 끝남(웹: 자료 추가 후 다시 검사)", **extra, **_paths(jd))
    except Exception as e:
        if ex is None:
            raise
        return _claude_hold(jd, job, e, ex)
    if ex is not None:
        job["claude_calls"] = ex.client.calls
    return _record(jd, job, st, pend)


def _act_add_q4(base, jd, job):
    """장면 3 전용: 빠진 2026Q4 합성 보고서를 넣는다(다시 검사는 따로 누른다)."""
    if job.get("case") != "scene3":
        raise WebError("이 버튼은 장면 3에서만 쓸 수 있습니다.")
    dst = _fund_dir(jd, job) / "statements"
    src = list((seed_funds(base) / job["fund_id"] / "statements").glob("2026Q4.*"))
    for p in src:
        shutil.copy2(p, dst / p.name)
    job["inputs_changed"] = True
    return "2026Q4 분기 보고서를 넣었습니다. [자료 추가 후 다시 검사]를 눌러 주세요."


# ============================================================ 업로드
def detect_fund_id(fund_dir: Path) -> str:
    """계약서(LPA) 머리말에서 읽은 펀드 식별자(엔진의 읽기 함수를 그대로 씀). 영문·숫자·-·_ 20자 이내가 아니면 'UPLOAD'.
    방문자가 펀드 ID를 직접 입력하지 않는다. 폴더 이름에는 쓰지 않는다(입력 폴더는 항상 'upload')."""
    docs = {}
    for p in agent.input_files(fund_dir, "documents"):
        try:
            d = read_document(p)
        except Exception:
            continue
        docs[d.doc_id] = d
    ref = agent._fund_reference(docs)
    return ref if ref and _FUND_ID_OK.match(ref) else "UPLOAD"


def upload_name_problem(name) -> str | None:
    """파일 이름 검사. 문제가 없으면 None."""
    if not isinstance(name, str) or not name.strip():
        return "파일 이름이 없음"
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        return "이름에 제어 문자가 있음"
    if any(c in name for c in "/\\:"):
        return "이름에 경로 문자(/ \\ :)가 있음"
    if ".." in name:
        return "이름에 '..'이 있음"
    if name.startswith("."):
        return "이름이 점(.)으로 시작함"
    if len(name) > MAX_NAME_LEN:
        return f"이름이 {MAX_NAME_LEN}자를 넘음"
    if not _NAME_OK.match(name):
        return "이름에 쓸 수 없는 글자가 있음(글자·숫자·공백·_ - ( ) . 만 가능)"
    if Path(name).suffix.lower() not in (".pdf", ".txt"):
        return "PDF 또는 TXT 파일만 받음"
    return None


def _content_problem(name: str, data: bytes, tmp: Path) -> str | None:
    """내용 검사: 빈 파일, 크기, PDF 형식(앞 5바이트 + 실제로 읽어 봄), TXT 글자 코드(UTF-8)."""
    if not data:
        return "빈 파일"
    if len(data) > MAX_FILE_BYTES:
        return f"파일이 {MAX_FILE_BYTES // (1024 * 1024)}MB를 넘음"
    if Path(name).suffix.lower() == ".pdf":
        if not data.startswith(b"%PDF-"):
            return "이름은 .pdf인데 내용이 PDF 형식이 아님"
        tmp.write_bytes(data)
        try:
            read_document(tmp)                      # 엔진과 같은 판독 함수로 한 번 읽어 본다
        except Exception:
            return "PDF를 읽을 수 없음(파일이 깨졌을 수 있음) → 다시 저장해 올려 주세요"
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "TXT 글자 코드가 UTF-8이 아님 → 메모장 등에서 UTF-8로 다시 저장해 올려 주세요"
    return None


def _act_upload(base, jd, job, kind=None, files=None):
    """파일 올리기. 파일마다 검사하고 통과한 것만 저장한다. 받지 않은 파일은 이름과 이유를 알린다."""
    if job.get("case") is not None:
        raise WebError("준비된 사례에는 파일을 올릴 수 없습니다. [업로드한 문서로 새 작업]을 눌러 주세요.")
    if kind not in UPLOAD_KINDS:
        raise WebError("올릴 자료 종류를 골라 주세요.")
    last = _read_json(jd / "result.json") or {}
    if (last.get("state") or {}).get("status") in ("done", "rejected") and not last.get("pending"):
        raise WebError("이미 끝난 작업입니다. 자료를 바꾸려면 [같은 파일로 새 작업 시작]이나 [업로드한 문서로 새 작업]을 눌러 주세요.")
    label, limit = UPLOAD_KINDS[kind]
    folder = (_fund_dir(jd, job) / kind)
    folder.mkdir(parents=True, exist_ok=True)
    space = jd.parent.parent
    sp = _read_json(space / "space.json", {}) or {}
    used = int(sp.get("uploaded_bytes") or 0)
    have = {p.name.lower(): p.name for p in folder.glob("*") if p.is_file()}
    stems = {Path(n).stem.lower(): n for n in have.values()}
    ok, bad = [], []
    tmp = jd / f".check_{uuid.uuid4().hex[:8]}.pdf"
    try:
        for item in files or []:
            try:
                name, data = item
                data = bytes(data)
            except (TypeError, ValueError):
                bad.append(("(알 수 없음)", "파일을 읽지 못함"))
                continue
            why = upload_name_problem(name)
            if not why and name.lower() in have:
                why = "같은 이름의 파일이 이미 있음"
            if not why and Path(name).stem.lower() in stems:
                why = (f"확장자만 다른 같은 이름의 파일({stems[Path(name).stem.lower()]})이 이미 있음 — "
                       "엔진은 같은 이름이면 PDF만 읽고 TXT를 무시하므로 하나만 올려 주세요")
            if not why and len(have) >= limit:
                why = f"{label}는 {limit}개까지 올릴 수 있음"
            if not why and used + len(data or b"") > MAX_SPACE_BYTES:
                why = f"방문자당 전체 {MAX_SPACE_BYTES // (1024 * 1024)}MB를 넘음"
            if not why:
                why = _content_problem(name, data, tmp)
            if why:
                bad.append((name if isinstance(name, str) else "(알 수 없음)", why))
                continue
            dst = folder / name
            if dst.resolve().parent != folder.resolve():          # 저장 위치가 이 작업 폴더 안인지 다시 확인
                bad.append((name, "저장 위치가 올바르지 않음"))
                continue
            dst.write_bytes(data)
            have[name.lower()] = name
            stems[Path(name).stem.lower()] = name
            used += len(data)
            ok.append(name)
    finally:
        tmp.unlink(missing_ok=True)
        sp["uploaded_bytes"] = used
        _write_json(space / "space.json", sp)
    if ok:
        job["inputs_changed"] = bool(job["runs"])
        if kind == "documents":
            job["fund_id"] = detect_fund_id(_fund_dir(jd, job))
    msg = (f"{label} 올림: " + ", ".join(ok)) if ok else ""
    if ok and fund_changed(job):
        msg += ". " + fund_changed_message(job)
    elif ok and last.get("pending"):
        msg += ". " + PENDING_CHANGED
    if bad:
        raise WebError(((msg + " / ") if msg else "") + "받지 않은 파일: " + "; ".join(f"{n} — {w}" for n, w in bad))
    if not ok:
        raise WebError("올릴 파일을 골라 주세요.")
    return msg


def _act_remove(base, jd, job, kind=None, name=None):
    """올린 파일 하나 빼기. 이 작업 폴더의 목록에 있는 이름만 받는다(경로·다른 작업의 파일은 뺄 수 없음).
    실행 중에는 작업 잠금이 막고, 끝난 작업(완료·반려)에서는 막는다."""
    if job.get("case") is not None:
        raise WebError("준비된 사례의 파일은 뺄 수 없습니다.")
    if kind not in UPLOAD_KINDS:
        raise WebError("뺄 자료 종류가 올바르지 않습니다.")
    last = _read_json(jd / "result.json") or {}
    if (last.get("state") or {}).get("status") in ("done", "rejected") and not last.get("pending"):
        raise WebError("이미 끝난 작업(완료·반려)의 파일은 뺄 수 없습니다. [같은 파일로 새 작업 시작]이나 [업로드한 문서로 새 작업]을 눌러 주세요.")
    label = UPLOAD_KINDS[kind][0]
    names = list_uploads(jd, job).get(kind) or []
    if not isinstance(name, str) or name not in names:            # 목록에 있는 이름과 정확히 같을 때만
        raise WebError(f"이 작업에 올린 {label} 목록에 없는 파일입니다.")
    p = _fund_dir(jd, job) / kind / name
    size = p.stat().st_size
    p.unlink()
    space = jd.parent.parent
    sp = _read_json(space / "space.json", {}) or {}
    sp["uploaded_bytes"] = max(0, int(sp.get("uploaded_bytes") or 0) - size)
    _write_json(space / "space.json", sp)
    if kind == "documents":
        job["fund_id"] = detect_fund_id(_fund_dir(jd, job))
    job["inputs_changed"] = bool(job["runs"])
    if fund_changed(job):
        return f"{label} 뺌: {name}. " + fund_changed_message(job)
    if last.get("pending"):                                 # 승인 대기 중에는 [자료 추가 후 다시 검사] 버튼이 없다
        return f"{label} 뺌: {name}. {PENDING_CHANGED}"
    return f"{label} 뺌: {name}." + (" 자료가 바뀌었습니다 → [자료 추가 후 다시 검사]를 눌러 주세요." if job["runs"] else "")


def list_uploads(jd: Path, job: dict) -> dict:
    if not job.get("folder"):
        return {}
    fd = _fund_dir(jd, job)
    return {k: sorted(p.name for p in (fd / k).glob("*") if p.is_file()) if (fd / k).is_dir() else [] for k in UPLOAD_KINDS}


def evidence_texts(jd: Path, job: dict) -> dict:
    """MFN 근거 파일의 글(승인자가 원문 인용을 고를 수 있게 화면에 보여 줌)."""
    out = {}
    for name in list_evidence(jd, job):
        try:
            out[name] = read_document(_fund_dir(jd, job) / "evidence" / name).text
        except Exception:
            out[name] = "(읽을 수 없음)"
    return out


# ============================================================ 합성 예시 문서 내려받기(PDF만)
EXAMPLES = {"F07": "F07 묶음(계약 문서·분기 보고서)", "F16": "F16 묶음(계약 문서·분기 보고서 + MFN 미행사 확인서 2027-01-15자, 2026년 전체)"}


def example_zip(base, which: str) -> bytes:
    """합성 예시 묶음(ZIP). 처음 부를 때 서버 임시 폴더에 만들고 이후 그대로 쓴다. 실제 계약서가 아님."""
    if which not in EXAMPLES and which not in FUND_IDS:     # 16개 합성 펀드 어느 것이든 내려받을 수 있다(F16은 MFN 확인서 포함)
        raise WebError("알 수 없는 예시입니다.")
    d = Path(base) / "_examples"
    p = d / f"{which}.zip"
    with _example_lock:
        if not p.is_file():
            src = seed_funds(base) / which
            if which == "F16":
                work = d / "F16_work" / "F16"
                shutil.rmtree(work.parent, ignore_errors=True)
                shutil.copytree(src, work)
                write_mfn_evidence(work, date="2027-01-15", period=ANNUAL)
                src = work
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for sub in ("documents", "statements", "evidence"):
                    for f in sorted((src / sub).glob("*.pdf")) if (src / sub).is_dir() else []:
                        z.write(f, f"{which}/{sub}/{f.name}")
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f".{which}.{uuid.uuid4().hex[:8]}.tmp"
            tmp.write_bytes(buf.getvalue())
            os.replace(tmp, p)
    return p.read_bytes()


_ACTIONS = {"start": _act_start, "decide": _act_decide, "recheck": _act_recheck, "add_q4": _act_add_q4, "upload": _act_upload,
            "remove": _act_remove}
_PROGRESS_ACTIONS = ("start", "decide", "recheck")


# ============================================================ 화면 문구 바꾸기
RECHECK_HINT = "[자료 추가 후 다시 검사] 버튼을 누르세요"
_FUND = r"(?:\s+[A-Za-z0-9_\-]+)?"
# 엔진 문구 ①·②(agent.check_intake·data_request_md): '자료를 statements(폴더)에 넣은 뒤(:) python -m feeguard recheck F12'
_CMD_PUT_RECHECK = re.compile(r"자료를 statements(?: 폴더)?에 넣은 뒤:?\s*python -m feeguard recheck" + _FUND)
# 엔진 문구 ③(runner.check_latest): '자료를 넣은 뒤 python -m feeguard recheck F12'
_CMD_AFTER_RECHECK = re.compile(r"넣은 뒤:?\s*python -m feeguard recheck" + _FUND)
_CMD_RECHECK = re.compile(r"python -m feeguard recheck" + _FUND)
_CMD_ANY = re.compile(r"python -m feeguard\s+[a-z\-]+[^\n)·→]*")
_WIN_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"'|),]*")
_POSIX_PATH = re.compile(r"(?<![\w.])/(?:tmp|var|home|mount|app|private|Users|usr|opt|root|workspaces?)/[^\s\"'|),]*")
# 기준 폴더를 지운 뒤 남을 수 있는 상대 경로(spaces/<공간 ID>/…, jobs/<작업 ID>/…)도 파일 이름만 남긴다
_REL_PATH = re.compile(r"(?<![\w.])(?:spaces|jobs)[\\/][^\s\"'|),]*")


def _basename(m) -> str:
    s = m.group(0).rstrip(".:;")
    tail = m.group(0)[len(s):]
    return re.split(r"[\\/]", s.rstrip("\\/"))[-1] + tail


def clean_text(text, jd: Path | None = None) -> str:
    """엔진 문구에서 명령줄 안내와 서버 경로를 웹 안내·파일 이름으로 바꾼다(원본 파일은 바꾸지 않음).
    경로는 기준 폴더를 떼지 않고 경로 전체를 파일 이름으로 바꾼다(공간 ID·작업 ID가 남지 않게)."""
    s = "" if text is None else str(text)
    s = _CMD_PUT_RECHECK.sub("분기 보고서를 올린 뒤 " + RECHECK_HINT, s)
    s = _CMD_AFTER_RECHECK.sub("올린 뒤 " + RECHECK_HINT, s)
    s = _CMD_RECHECK.sub(RECHECK_HINT, s)
    s = _CMD_ANY.sub("웹 화면의 버튼", s)
    s = (s.replace("--review-from/--review-to", "의뢰 기간 칸").replace("--review-from", "의뢰 기간 칸").replace("--review-to", "의뢰 기간 칸")
         .replace("statements 폴더에 넣은 뒤", "분기 보고서를 올린 뒤").replace("statements에 넣은 뒤", "분기 보고서를 올린 뒤")
         .replace("documents 폴더에서 제외 후 재실행", "계약 문서 목록에서 뺀 뒤 " + RECHECK_HINT)   # '빼고 후 재실행' 방지
         .replace("documents 폴더에서 제외", "계약 문서 목록에서 빼고").replace("documents 폴더에서 빼고", "계약 문서 목록에서 빼고"))
    s = _WIN_PATH.sub(_basename, s)
    s = _POSIX_PATH.sub(_basename, s)
    s = _REL_PATH.sub(_basename, s)
    return claude_read.redact_shape(s)                  # W: 키 모양 글자 2차 방어(규칙 판독 문구에는 해당 글자가 없어 그대로)


def _clean_obj(o, jd):
    if isinstance(o, str):
        return clean_text(o, jd)
    if isinstance(o, list):
        return [_clean_obj(x, jd) for x in o]
    if isinstance(o, dict):
        return {k: _clean_obj(v, jd) for k, v in o.items()}
    return o


# ============================================================ 화면 값
def _published_file(st: dict, name: str) -> str | None:
    d = (st.get("published") or {}).get("dir")
    if not d:
        return None
    p = Path(d) / name
    return p.read_text(encoding="utf-8") if p.is_file() else None


def _quarters(st: dict) -> list[dict]:
    """분기별 표 + 원인 진단. 한 후보 안의 여러 원인은 엔진에서 '함께 일어남'이라는 뜻이라 ' + '로 잇는다.
    진단 상태(엔진의 원인 진단): ok(차이 없음) / explained(후보 1개가 금액을 재현) / ambiguous(여러 후보가 같은 금액을 재현) / unexplained.
    C: 후보마다 근거 조항(evidence: 한국어 줄 목록) — 내부 메모와 같은 함수(feeguard.evidence)로 고른다(웹이 따로 고르지 않음)."""
    out = []
    tl = (st.get("approval") or {}).get("timeline") or {}
    qinfo = {(x.get("quarter") or {}).get("period"): x.get("quarter") for x in st.get("statements") or [] if isinstance(x, dict)}
    for q in (st.get("results") or {}).get("quarters") or []:
        dg = q.get("diagnosis") or {}
        cs = [c for c in dg.get("candidates") or [] if c.get("ko")]
        qd = qinfo.get(q.get("period"))
        ev = [[ko_line(x) for x in quarter_evidence(tl, qd, c.get("hypotheses") or [])] if (tl and qd) else [] for c in cs]
        out.append({"period": q.get("period"), "flag": bool(q.get("flag")), "integrity": q.get("integrity") or [],
                    "rows": [{k: r.get(k) for k in ("label", "billed", "expected", "diff", "flag")} for r in q.get("rows") or []],
                    "diagnosis": dg.get("status") or "ok", "candidates": [" + ".join(c["ko"]) for c in cs], "evidence": ev})
    return out


def _carries(st: dict) -> list[dict]:
    """성과보수(분배)별 청구·재계산·차이·원인 후보·근거 조항(feeguard.evidence로 고름, 웹이 따로 고르지 않음)."""
    tl = (st.get("approval") or {}).get("timeline") or {}
    out = []
    for c in (st.get("results") or {}).get("carries") or []:
        cs = [x for x in c.get("candidates") or [] if x.get("ko")]
        ev = []
        for k, x in enumerate(cs, 1):
            lines = [ko_line(y) for y in carry_evidence(tl, carry_dates(c), x.get("hypotheses") or [])] if tl else []
            if lines:
                ev.append("근거(이 분배 계산에 적용된 조항):" if len(cs) == 1 else f"후보 {k} 근거(이 분배 계산에 적용된 조항):")
                ev += [f"- {y}" for y in lines]
        out.append({"date": c.get("date"), "billed": str(c.get("billed")), "expected": str((c.get("expected") or {}).get("gp_carry")),
                    "diff": str(c.get("diff")), "flag": bool(c.get("flag")), "history_flag": bool(c.get("history_flag")),
                    "diagnosis": c.get("status") or "ok", "candidates": [" + ".join(x["ko"]) for x in cs], "evidence": ev})
    return out


def _crosschecks(st: dict) -> list[dict]:
    """W: 부속문서마다 규칙 판독과 Claude 판독의 대조 기록(제품이 만든 crosscheck 기록을 그대로 옮김)."""
    ext, out = st.get("ext") or {}, []
    for d in st.get("docs") or []:
        if d.get("kind") not in ("amendment", "side_letter", "notice"):
            continue
        cc = (ext.get(d["doc_id"]) or {}).get("crosscheck")
        if not cc:
            continue
        out.append({"doc": d["doc_id"], "kind": d["kind"], "status": cc.get("status"), "status_ko": CC_STATUS_KO.get(cc.get("status"), cc.get("status")),
                    "diffs": [{k: x.get(k) for k in ("item", "label", "rule", "claude", "quote", "section")} for x in cc.get("diffs") or []],
                    "rejected": list(cc.get("rejected") or []), "proposals": list(cc.get("proposals") or []),
                    "error": claude_read.redact(cc["error"]) if cc.get("error") else None})
    return out


READ_OK = "통과(인용·값·조항)"


def _reader_rows(st: dict, timeline: dict) -> list[dict]:
    """W: 승인 조건표의 줄마다(화면과 같은 순서) 누가 읽었는지와 원문 대조 결과. 조건표에는 원문 대조(1·2단계)를 통과한 값만 들어간다."""
    ext, rows = st.get("ext") or {}, []
    for f, entries in timeline.items():
        for e in entries:
            kind, x = e.get("kind"), ext.get(e.get("doc")) or {}
            if kind == "human":
                rows.append({"who": "승인자 수정", "check": "해당 없음(승인자 입력값)"})
            elif kind == "lpa":
                r = x.get(f) or {}
                rows.append({"who": reader_label(r.get("extractor")), "check": READ_OK} if r else {"who": "판독 기록 없음", "check": "확인 안 됨"})
            else:
                cc = x.get("crosscheck")
                who = ("규칙·Claude 각각 읽어 같음" if cc.get("status") == "agree" else f"규칙(Claude 대조: {CC_STATUS_KO.get(cc.get('status'))})") if cc else "규칙"
                rows.append({"who": who, "check": READ_OK})
    return rows


DIAGNOSIS_TEXT = {"explained": "원인 후보(금액 재현됨, 확정 아님): {c}",
                  "ambiguous": "원인 확정 불가: 아래 설명이 모두 같은 금액을 재현함",
                  "unexplained": "원인 미상: 담당자 확인 필요"}


def diagnosis_lines(q: dict) -> list[str]:
    """화면에 보일 원인 진단 문장(차이 없는 분기는 빈 목록)."""
    s = q.get("diagnosis")
    if s == "explained":
        return [DIAGNOSIS_TEXT[s].format(c=q["candidates"][0])]
    if s == "ambiguous":
        return [DIAGNOSIS_TEXT[s]] + [f"- {c}" for c in q["candidates"]]
    if s == "unexplained":
        return [DIAGNOSIS_TEXT[s]]
    return []


NO_CLAUSE_TEXT = "재현되는 설명이 없어 근거 조항을 붙이지 않음"


def evidence_lines(q: dict) -> list[str]:
    """화면에 보일 근거 조항 줄(C). 원인 후보 1개면 그 근거, 여러 개면 후보마다, 원인 미상이면 근거가 없다는 문장, 차이 없으면 빈 목록."""
    s, ev = q.get("diagnosis"), q.get("evidence") or []
    if s == "unexplained":
        return [NO_CLAUSE_TEXT]
    if s not in ("explained", "ambiguous") or not ev:
        return []
    out = []
    for k, lines in enumerate(ev, 1):
        out.append("근거(이 분기 계산에 적용된 조항):" if s == "explained" else f"후보 {k} 근거(이 분기 계산에 적용된 조항):")
        out += [f"- {x}" for x in lines] or ["- 근거 조항 없음(이 계산에 쓰인 해당 조건이 없음)"]
    return out


PENDING_CHANGED = ("자료가 바뀌었습니다 → [결정 제출]을 누르면 이 승인 요청은 무효가 되고(고른 결정은 적용되지 않음), "
                   "바뀐 자료로 다시 검사합니다. 검사 결과에 따라 새 승인 요청이 나오거나, 필요한 자료를 요청하거나(자료 대기), "
                   "입력 확인이 필요해 멈춥니다.")
CHANGED_LABEL = "자료 바뀜 · 다시 검사 전"
CHANGED_NEXT = "[자료 추가 후 다시 검사]를 누르세요."
CHANGED_BASIS = "이전 검사 뒤에 자료가 바뀌었습니다(올리거나 뺌). 바뀐 자료는 [자료 추가 후 다시 검사]를 눌러야 검사합니다."
FUND_CHANGED_LABEL = "펀드 ID 바뀜 · 새 작업 필요"


def _next_step(status, pend, case, changed=False, pend_changed=False) -> str:
    if pend and pend_changed:
        return PENDING_CHANGED
    if pend:
        return "조건표와 근거 원문을 확인하고 승인·보류·반려 중 하나를 고르세요."
    if changed:
        return CHANGED_NEXT
    if status == "done":
        return ("내부 검토 메모와 영문 질의서 초안을 확인하세요. 질의서는 초안이며 이 도구는 발송하지 않습니다. "
                "결과 발행 승인(내부 확정)은 이 화면에서 하지 않습니다.")
    if status == "awaiting_documents":
        return ("[2026Q4 보고서 넣기]를 누른 뒤 [자료 추가 후 다시 검사]를 누르세요." if case == "scene3"
                else "아래 필요한 자료를 올린 뒤 [자료 추가 후 다시 검사]를 누르세요.")
    if status == "needs_human":
        return "자료 요청서 초안을 확인하고, 자료를 보완해 [자료 추가 후 다시 검사]를 누르세요."
    if status == "stopped_input":
        return ("중단 이유를 확인하세요. 투자자·의뢰 기간을 잘못 넣었으면 [같은 파일로 새 작업 시작]에서 고치고, "
                "문서가 문제면 고친 문서를 올린 뒤 [자료 추가 후 다시 검사]를 누르세요." if case is None
                else "중단 이유를 확인하고 입력 문서를 고친 뒤 [자료 추가 후 다시 검사]를 누르세요.")
    if status == "rejected":
        return "반려된 결과입니다. 다시 하려면 [새로 시작]을 누르세요."
    return "상태를 확인한 뒤 [새로 시작]으로 다시 해 보세요."


def _explain(st: dict, pend, status_label, next_step) -> dict:
    """장면마다 보여 줄 '적용한 근거 · 판정 이유 · 다음에 필요한 조치'(값은 실행 결과에서 읽음)."""
    src = pend or st
    res = (src.get("resolution") if src is st else None) or {}
    excluded = (pend or {}).get("excluded_documents") or res.get("excluded_documents") or []
    timeline = (pend or {}).get("timeline") or res.get("timeline") or {}
    basis = [f"적용하지 않음: {e.get('doc')} — {e.get('reason')}" for e in excluded]
    for f in ("mgmt_rate_ip", "mgmt_rate_post"):
        for e in timeline.get(f) or []:
            if "Side" in str(e.get("doc")) or e.get("kind") == "side_letter":
                basis.append(f"적용함: {e.get('doc')} §{e.get('section')} {FIELD_KO.get(f, f)} {e.get('value')}")
    it = st.get("intake") or {}
    if it.get("specified"):
        miss = ", ".join(q["period"] for q in it.get("missing") or []) or "없음"
        basis.append(f"의뢰 범위의 예상 분기 {', '.join(it.get('expected') or [])} / 받은 분기 {', '.join(it.get('received') or []) or '없음'} / 없는 분기 {miss}")
    q1 = None
    qs = (st.get("results") or {}).get("quarters") or []
    if qs:
        q1 = qs[0].get("expected", {}).get("gross_fee")
    reason = status_label + (f" — {st.get('stop_reason')}" if st.get("stop_reason") and not pend else "")
    if q1:
        reason += f" · {qs[0].get('period')} 총 관리보수 재계산 {q1}"
    return {"basis": basis or ["계약 문서에서 읽은 조건표(아래 근거 원문 참고)"], "reason": reason, "next": next_step}


def status_label(status, pend) -> str:
    if pend:
        return "승인 대기"
    return {"done": DONE_LABEL, "awaiting_documents": "자료 대기(계산·승인 요청 없음)", "needs_human": "보류·사람 확인 필요",
            "stopped_input": "입력 확인 필요(계산하지 않음)", "rejected": "반려", "failed": "저장 실패"}.get(status, status or "실행 전")


def load_view(base, sid, jid) -> dict:
    """화면이 다시 그려질 때마다 작업 폴더에서 다시 읽는다(세션 메모리에만 두지 않음)."""
    jd = job_dir(base, sid, jid)
    job = _read_json(jd / "job.json") or {}
    last = _read_json(jd / "result.json") or {}
    st, pend = last.get("state") or {}, last.get("pending")
    status = st.get("status") if st else None
    case = job.get("case")
    # 이전 검사 뒤 자료를 추가했고 아직 다시 검사하지 않음 → 지난 결과의 '자료 대기·필요한 자료' 안내를 보이지 않는다
    changed = bool(job.get("inputs_changed")) and not pend and status in ("awaiting_documents", "needs_human", "stopped_input", "failed")
    v = {"job_id": jid, "case": case, "case_title": CASES[case]["title"] if case else "업로드한 문서",
         "case_about": CASES[case]["about"] if case else "", "fund_id": job.get("fund_id"), "investor": job.get("investor"),
         "period": job.get("period"), "amendments": job.get("amendments"), "running": _lock_active(jd / ".busy"),
         "has_run": bool(job.get("runs")), "run_id": job.get("current"), "status": "awaiting_approval" if pend else status,
         "evidence_files": list_evidence(jd, job), "uploads": list_uploads(jd, job), "inputs_changed": changed}
    v["status_label"] = CHANGED_LABEL if changed else status_label(status, pend)
    v["next_step"] = _next_step(status, pend, case, changed, pend_changed=bool(pend and job.get("inputs_changed")))
    claude = job.get("reader") == "claude"             # W: 아래 값은 Claude로 읽기 작업에만 붙인다(규칙 작업의 화면 값은 그대로)
    if claude:
        label = claude_read.model_label(job.get("claude_model"))
        v.update(reader="claude", claude_model=label, claude_calls=job.get("claude_calls"))
        if job.get("claude_hold"):
            reason = claude_read.redact(job["claude_hold"])
            v.update(status="claude_hold", status_label=CLAUDE_HOLD_LABEL, next_step=CLAUDE_HOLD_NEXT, has_run=True, claude_hold=reason)
            v["explain"] = {"basis": [f"읽기 방식: Claude({label})로 읽기 — 계약 문서를 보냈으나 판독을 받지 못함(호출 {job.get('claude_calls') or 0}회)"],
                            "reason": f"{CLAUDE_HOLD_LABEL} — {reason}", "next": CLAUDE_HOLD_NEXT}
            return v
    if not st:
        return v
    rep = st.get("report") or {}
    v.update({
        "stop_reason": None if changed else clean_text(st.get("stop_reason"), jd),
        "events": _clean_obj([{k: e.get(k) for k in ("t", "stage", "tool", "msg", "level")} for e in st.get("events") or []], jd),
        "pending": _clean_obj({k: (pend or {}).get(k) for k in ("timeline", "issues", "errors", "excluded_documents", "previous_edits",
                                                                 "previous_approval", "review_scope", "notes", "revision")}, jd) if pend else None,
        "quarters": _quarters(st),
        "summary": {k: (rep.get("summary") or {}).get(k) for k in ("n_issues", "n_quarters_checked", "net_fee_overbilled_total",
                                                                  "carryforward_shortfall_end", "carry_diff", "judgment_basis",
                                                                  "n_reviewer_judgments", "scope_specified")} if rep else None,
        "review_md": clean_text(rep.get("review_md"), jd) if rep.get("review_md") else None,
        "letter_md": clean_text(rep.get("letter_md"), jd) if rep.get("letter_md") else None,
        "data_request": (clean_text(_published_file(st, "data_request.md"), jd)
                         if _published_file(st, "data_request.md") and not changed else None),
        "missing": [] if changed else _clean_obj((st.get("intake") or {}).get("missing") or [], jd),
        "can_add_q4": case == "scene3" and status == "awaiting_documents"
                      and not list((_fund_dir(jd, job) / "statements").glob("2026Q4.*")),
        "can_recheck": status in ("awaiting_documents", "needs_human", "stopped_input", "failed") and not pend,
        "evidence_texts": _clean_obj(evidence_texts(jd, job), jd) if pend else {},
    })
    carries = _carries(st)
    if carries:                                         # 분배가 있을 때만(기존 준비 사례·예시 묶음에는 분배가 없어 화면이 그대로)
        v["carries"] = carries
    if claude:
        ccs = _crosschecks(st)
        v.update(crosschecks=_clean_obj(ccs, jd), crosscheck_error=any(c["status"] == "error" for c in ccs),
                 reader_rows=_reader_rows(st, (pend or {}).get("timeline") or {}) if pend else [])
    if fund_changed(job):                               # 이어서 검사할 수 없음 → 새 작업 안내만
        msg = fund_changed_message(job)
        v.update(status_label=FUND_CHANGED_LABEL, next_step=msg, can_recheck=False, fund_changed=True,
                 stop_reason=None, missing=[], data_request=None)
        v["explain"] = {"basis": [CHANGED_BASIS], "reason": FUND_CHANGED_LABEL, "next": msg}
    elif changed:
        v["explain"] = {"basis": [CHANGED_BASIS], "reason": CHANGED_LABEL, "next": CHANGED_NEXT}
    else:
        v["explain"] = _clean_obj(_explain(st, pend, v["status_label"], v["next_step"]), jd)
    return v
