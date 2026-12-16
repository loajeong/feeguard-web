"""장기 메모리: 승인된 조건표를 '어떤 문서 묶음을 근거로, 누가, 언제, 무엇을 고쳐' 승인했는지와 함께 저장.

외부 평가 7번: "오래된 조건을 정확하게 계산하는 오류"를 막으려면 승인이 문서·적용 기간과 연결돼야 한다.
  · 문서 묶음 지문(docset hash) = 펀드 문서 각각의 SHA-256을 모아 다시 해시
  · 같은 지문일 때만 기존 승인을 재사용. 변경계약 등 문서가 하나라도 바뀌면 지문이 달라져 다시 추출·승인
  · 조건표 자체가 시행일이 있는 타임라인이라, 승인 이후 분기에도 적용 기간에 맞는 값을 쓴다
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

LOCK_STALE_SECONDS = 60        # 잠금을 쥔 프로세스가 살아 있어도 이보다 오래된 잠금은 버려진 것으로 본다(발행은 보통 1초 이내)
LOCK_TIMEOUT_SECONDS = 75      # 이 시간 안에 잠금을 얻지 못하면 실패로 끝낸다(조용히 덮어쓰지 않음)
LOCK_RELEASE_RETRY_SECONDS = 2  # v3.4: 잠금 파일 삭제가 거부되면(Windows) 이 시간까지 다시 시도


class LockTimeout(RuntimeError):
    """잠금을 제한 시간 안에 얻지 못함(v3.4 항목 4). RuntimeError의 하위 종류라 기존 처리와 호환되고, 이것만 골라 '거부'로 바꿀 수 있다."""


def atomic_write(path: Path, text: str):
    """임시 파일에 UTF-8 바이트로 쓴 뒤 교체한다(v3.3). 쓰는 도중 프로세스가 죽어도 원래 파일은 온전히 남는다.
    Windows에서는 다른 프로세스가 대상 파일을 잠시 읽는 중이면 교체가 거부될 수 있어 짧게 다시 시도한다."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(text.encode("utf-8"))
    for i in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 39:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def _pid_alive(pid: int) -> bool:
    """잠금을 쥔 프로세스가 살아 있는지. Windows에서 os.kill(pid, 0)은 그 프로세스를 종료시키므로 쓰지 않는다."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return k.GetLastError() == 5                 # 접근 거부 = 살아 있으나 권한 없음
        try:
            code = ctypes.c_ulong()
            return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259    # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def file_lock(path: Path, timeout: float = None, stale: float = None):
    """여러 프로세스·스레드가 같은 파일을 동시에 고치지 못하게 하는 잠금 파일(v3.3, 운영체제 공통: 배타적 생성 O_EXCL).
    쥔 프로세스가 죽었거나(강제 종료) 너무 오래된 잠금은 정리한다. 기한 안에 얻지 못하면 RuntimeError."""
    timeout = LOCK_TIMEOUT_SECONDS if timeout is None else timeout
    stale = LOCK_STALE_SECONDS if stale is None else stale
    path = Path(path)
    token = f"{os.getpid()} {time.time():.6f} {uuid.uuid4().hex}"
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
            break
        except PermissionError:
            # Windows: 지우는 중인 파일 이름은 잠시 다시 만들 수 없다(삭제 대기) → 오류로 멈추지 않고 제한 시간까지 다시 시도
            if time.monotonic() > deadline:
                raise LockTimeout(f"잠금을 얻지 못함({path.name}, {timeout:.0f}초 초과) — 다른 승인·발행이 진행 중일 수 있음") from None
            time.sleep(0.02)
            continue
        except FileExistsError:
            try:
                held = path.read_text(encoding="utf-8")
                pid, ts = int(held.split()[0]), float(held.split()[1])
            except (OSError, ValueError, IndexError):
                try:                    # v3.4: 읽기와 시각 확인 사이에 상대가 지울 수 있다(2026-12-15 lock_contention_check.py에서 FileNotFoundError 관측)
                    ts = path.stat().st_mtime
                except OSError:
                    ts = time.time()
                held, pid = None, 0
            if (held is not None or time.time() - ts > 2) and (not _pid_alive(pid) or time.time() - ts > stale):
                try:                                                        # 버려진 잠금 정리: 본 내용과 같을 때만 지운다
                    if not path.exists() or held is None or path.read_text(encoding="utf-8") == held:
                        path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
            if time.monotonic() > deadline:
                raise LockTimeout(f"잠금을 얻지 못함({path.name}, {timeout:.0f}초 초과) — 다른 승인·발행이 진행 중일 수 있음")
            time.sleep(0.02)
    try:
        yield
    finally:
        _release(path, token)


def _release(path: Path, token: str, retry_seconds: float = LOCK_RELEASE_RETRY_SECONDS):
    """잠금 풀기: 내 토큰과 같을 때만 지운다. v3.4 항목 4(②-가): Windows에서는 기다리는 쪽이 잠금 파일을 읽는 순간 삭제가
    PermissionError로 거부될 수 있다(2026-12-15 lock_contention_check.py 측정: 600회 중 6회 거부, 전체 186.7초, 가장 긴 대기 61초).
    거부되면 짧은 간격으로 약 2초까지 다시 시도한다(atomic_write와 같은 방식). 끝내 못 지우면 예전처럼 조용히 넘어간다."""
    end = time.monotonic() + retry_seconds
    while True:
        try:
            if path.read_text(encoding="utf-8") == token:
                path.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if time.monotonic() > end:
                return
            time.sleep(0.01)
        except OSError:
            return


def lock_held(path: Path) -> bool:
    """이 프로세스가 잠금 파일을 쥐고 있는지(v3.4 항목 4: 잠금 안에서만 부르는 함수의 단언용). 같은 프로세스의 스레드는 구별하지 않는다."""
    try:
        return int(Path(path).read_text(encoding="utf-8").split()[0]) == os.getpid()
    except (OSError, ValueError, IndexError):
        return False


def terms_hash(timeline: dict) -> str:
    """이번 실행이 문서에서 정한 조건표(사람 수정 전)의 지문. 값·시행일·근거 위치가 하나라도 다르면 달라진다."""
    return hashlib.sha256(json.dumps(timeline, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def docset_hash(docs: list[dict]) -> str:
    h = hashlib.sha256()
    for d in sorted(docs, key=lambda d: d["doc_id"]):
        h.update(f"{d['doc_id']}:{d['sha256']}\n".encode())
    return h.hexdigest()


class ApprovalMemory:
    """조건 승인 저장소. v3.1(2026-12 재평가 4.2):
      · 재사용 조건 = 펀드 + 투자자 + 계약 문서 지문 + 이번 실행이 정한 조건표 지문 + 계산 규칙 버전이 모두 같을 때
      · 평가 모드(스크립트) 승인은 별도 저장소(<memory_dir>/_scripted)에만 둔다 → 사람 실행의 저장소에는 섞이지 않음
      · 재사용은 '다시 묻지 않기'에만 쓰고, 계산은 항상 이번 실행의 조건표로 한다(agent.approve)."""

    def __init__(self, root, scripted: bool = False):
        self.root = Path(root) / "_scripted" if scripted else Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _p(self, fund):
        return self.root / f"{fund}.json"

    def lock(self, fund):
        """이 펀드 승인 기록의 읽기-수정-쓰기 구간 잠금(v3.3: 같은 펀드의 여러 투자자를 동시에 승인해도 버전이 꼬이지 않게)."""
        return file_lock(self.root / f"{fund}.json.lock")

    def _need_lock(self, fund):
        if not lock_held(self.root / f"{fund}.json.lock"):
            raise RuntimeError(f"승인 기록({fund}) 잠금을 쥐지 않은 채 기록을 바꾸려 함 — 호출하는 쪽에서 lock()으로 감싸야 함")

    def find_run(self, fund, run_id) -> dict | None:
        """이 실행이 저장한 승인 기록(발행 중단 복구에서 사용)."""
        return next((v for v in self.history(fund) if v.get("run_id") == run_id), None)

    def find_id(self, fund, approval_id) -> dict | None:
        """승인 ID로 기록을 찾는다(예전 기록은 record_id()의 고정 ID로)."""
        return next((v for v in self.history(fund) if self.record_id(fund, v) == approval_id), None)

    @staticmethod
    def record_id(fund, rec: dict) -> str:
        """승인 기록의 고유 ID(v3.4 항목 4). ID가 없는 예전 기록은 파일을 고치지 않고 내용에서 고정 ID를 계산한다
        (펀드·번호·저장 시각·실행 ID) — 번호가 겹친 예전 기록도 서로 다른 ID가 된다."""
        if rec.get("approval_id"):
            return rec["approval_id"]
        key = f"{fund}|{rec.get('version')}|{rec.get('saved_at')}|{rec.get('run_id')}"
        return "legacy-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]

    def _raw(self, fund) -> dict:
        p = self._p(fund)
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        d.setdefault("fund_id", fund)
        d.setdefault("versions", [])
        return d

    def _write(self, fund, d: dict):
        atomic_write(self._p(fund), json.dumps(d, ensure_ascii=False, indent=1))

    @staticmethod
    def _next(d: dict) -> int:
        """발급한 적 있는 번호(남은 기록·되돌린 기록·마지막 발급 번호) 중 가장 큰 번호 + 1 → 되돌리거나 지운 번호를 다시 쓰지 않는다."""
        used = [v.get("version") or 0 for v in d.get("versions", [])] + [w.get("version") or 0 for w in d.get("withdrawn", [])]
        return max([d.get("last_version") or 0] + used) + 1

    def next_version(self, fund) -> int:
        """다음 승인 번호. 확정은 lock() 안에서 save()가 한다(밖에서 부르면 미리 보기 값)."""
        return self._next(self._raw(fund))

    def history(self, fund) -> list:
        return self._raw(fund)["versions"]

    def lookup(self, fund, dhash, investor=None, thash=None, rules_version=None) -> dict | None:
        for v in reversed(self.history(fund)):
            if v.get("superseded_by") or v["docset_hash"] != dhash:
                continue
            if (v.get("investor"), v.get("terms_hash"), v.get("rules_version")) != (investor, thash, rules_version):
                continue
            return v
        return None

    def latest_for(self, fund, investor) -> dict | None:
        """같은 펀드·투자자의 가장 최근 승인(문서가 바뀌었어도). 재사용하지 않을 때 '이전 수정 내역'을 보여 주는 데 쓴다."""
        return next((v for v in reversed(self.history(fund)) if v.get("investor") == investor), None)

    def save(self, fund, record: dict) -> dict:
        """승인 기록 저장. 반드시 lock(fund) 안에서 부른다(안에서 잠금을 다시 잡지 않음 — 재진입 불가).
        v3.4 항목 4: 번호 = 발급한 적 있는 가장 큰 번호 + 1(이력 길이 아님), 고유 ID = record의 approval_id/pending_id 또는 새 UUID."""
        self._need_lock(fund)
        d = self._raw(fund)
        vs = d["versions"]
        nv = self._next(d)
        aid = record.get("approval_id") or record.get("pending_id") or uuid.uuid4().hex
        record = {**{k: v for k, v in record.items() if k not in ("pending_version", "pending_id")},
                  "approval_id": aid, "version": nv, "saved_at": datetime.now().isoformat(timespec="seconds")}
        for v in vs:
            if v.get("superseded_by") or v.get("investor") != record.get("investor"):
                continue                                           # 다른 투자자의 승인은 건드리지 않는다
            if v["docset_hash"] != record["docset_hash"]:
                v["superseded_by"], v["superseded_by_id"], v["superseded_reason"] = nv, aid, "문서 묶음 변경"
            elif v.get("terms_hash") != record.get("terms_hash") or v.get("rules_version") != record.get("rules_version"):
                v["superseded_by"], v["superseded_by_id"], v["superseded_reason"] = nv, aid, "조건표 또는 계산 규칙 변경"
        vs.append(record)
        d["last_version"] = nv
        self._write(fund, d)
        return record

    def withdraw(self, fund, approval_id: str, reason: str) -> dict | None:
        """방금 저장한 승인 기록을 되돌린다(발행 실패·중단 복구). 번호가 아니라 고유 ID로 찾고, 반드시 lock(fund) 안에서 부른다.
        기록은 versions에서 빼되 withdrawn 목록에 ID·번호·실행·시각·사유를 남기고, 그 번호는 다시 쓰지 않는다.
        이 기록이 남긴 대체 표시(superseded_by_id)는 원래대로 돌린다."""
        self._need_lock(fund)
        d = self._raw(fund)
        keep, gone = [], None
        for v in d["versions"]:
            if gone is None and self.record_id(fund, v) == approval_id:
                gone = v
            else:
                keep.append(v)
        if gone is None:
            return None
        for v in keep:
            if v.get("superseded_by_id") == approval_id:
                for k in ("superseded_by", "superseded_by_id", "superseded_reason"):
                    v.pop(k, None)
        d["versions"] = keep
        d["last_version"] = max(d.get("last_version") or 0, gone.get("version") or 0)
        d.setdefault("withdrawn", []).append({"approval_id": approval_id, "version": gone.get("version"), "run_id": gone.get("run_id"),
                                              "investor": gone.get("investor"), "reason": reason,
                                              "at": datetime.now().isoformat(timespec="seconds")})
        self._write(fund, d)
        return gone

    def clear(self, fund=None):
        """--fresh: 승인 기록(versions)을 비운다. v3.4 항목 4: 펀드 잠금 안에서 하고, 발급한 번호(last_version)·되돌린 기록(withdrawn)은
        남겨 번호를 다시 쓰지 않는다. 파일이 없으면 만들지 않는다."""
        funds = [fund] if fund else [p.stem for p in self.root.glob("*.json")]
        for f in funds:
            if not self._p(f).exists():
                continue
            with self.lock(f):
                d = self._raw(f)
                d["last_version"] = self._next(d) - 1
                d.setdefault("cleared", []).append({"at": datetime.now().isoformat(timespec="seconds"), "count": len(d["versions"])})
                d["versions"] = []
                self._write(f, d)
