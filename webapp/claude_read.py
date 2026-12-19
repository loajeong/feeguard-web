"""W: 웹의 'Claude로 읽기' — API 키 읽기와 Claude 호출 감싸기 (streamlit 없이도 불러올 수 있다).

이 파일이 웹에서 키를 다루는 유일한 곳이다(tests/test_webapp_core.py::test_16 예외, 사용자 승인 2026-12-19).
  · 키는 Streamlit 비밀 설정(st.secrets) → 환경 변수 순으로 '읽기만' 한다. 환경 변수에 쓰지 않고, 세션·작업 파일·기록·화면에 남기지 않는다.
  · 계약서 판독은 제품의 ClaudeExtractor를 그대로 쓴다(LPA는 Claude, 부속문서는 규칙·Claude 대조). 계산은 하지 않는다.
  · 호출은 Meter가 감싼다: 실행 1번당·서버 하루 호출 상한, 실행 1번 시간 상한, 호출 1번 시간 초과, 진행 알림.
    SDK 자체 재시도는 끄고(max_retries=0) 일시 오류(시간 초과·연결·429·5xx)만 여기서 1번 다시 보낸다 — 다시 보낸 요청도 상한에 1회로 센다.
  · 호출 오류는 '종류·상태 코드'만 담은 문장(ClaudeFailed)으로 바꿔 제품에 넘긴다. 원래 오류 문장(요청 정보가 들어 있을 수 있음)은 쓰지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

KEY_NAME = "ANTHROPIC_API_KEY"                 # 비밀 설정·환경 변수 이름(값이 아님)
MODEL_SETTING = "FEEGUARD_CLAUDE_MODEL"        # 선택: 모델 바꾸기(아래 허용 목록만)
MODELS = {"claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5"}
DEFAULT_MODEL = "claude-opus-5-5"              # B 실측(2026-12-18): 일치 완료 14/14, 잘못 완료 0

SESSION_RUNS = 3          # 방문자 공간(세션)당 Claude 실행
DAY_RUNS = 30             # 서버 하루 Claude 실행(한국 날짜)
DAY_CALLS = 100           # 서버 하루 Claude 호출(다시 보낸 요청 포함)
RUN_CALLS = 8             # 실행 1번당 호출(다시 보낸 요청 포함)
CALL_TIMEOUT = 40         # 호출 1번 시간 초과(초)
RETRIES = 1               # 일시 오류 때 다시 보내는 횟수(여기서 직접, 횟수에 셈)
RUN_SECONDS = 180         # 실행 1번이 이보다 오래 걸리면 새 호출을 하지 않음
MAX_DOCS = 5              # Claude 경로 계약 문서 수
MAX_PAGES = 20            # Claude 경로 문서당 쪽수
MAX_CHARS = 20000         # Claude 경로 문서당 글자 수
USAGE_FILE = "_claude_usage.json"
KST = timezone(timedelta(hours=9))
_KEY_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")


class ClaudeFailed(RuntimeError):
    """화면·기록에 그대로 남겨도 되는 실패 사유(키·요청 정보 없음)."""


# ============================================================ 키·모델
def _secret(name):
    try:
        import streamlit as st
        v = st.secrets.get(name)
    except Exception:                          # 비밀 설정 파일이 없거나 streamlit 실행 환경이 아님
        v = None
    if not v:
        v = os.environ.get(name)
    v = str(v).strip() if v else ""
    return v or None


def get_key():
    return _secret(KEY_NAME)


def model() -> str:
    m = _secret(MODEL_SETTING)
    return m if m in MODELS else DEFAULT_MODEL


def model_label(m=None) -> str:
    return MODELS.get(m or model(), str(m))


def status() -> dict:
    """키가 있는지(값은 돌려주지 않음)."""
    if not get_key():
        return {"ok": False, "reason": "서버에 API 키가 설정되지 않아 Claude로 읽기를 쓸 수 없습니다(규칙 판독은 쓸 수 있음).",
                "model_label": model_label()}
    return {"ok": True, "reason": "", "model_label": model_label()}


def redact(text) -> str:
    """2차 방어: 화면·기록으로 나가는 글에서 키 모양과 키 값을 지운다."""
    s = "" if text is None else str(text)
    k = get_key()
    if k and len(k) >= 8:
        s = s.replace(k, "[키 가림]")
    return _KEY_SHAPE.sub("[키 가림]", s)


def redact_shape(text) -> str:
    """키 값을 읽지 않고 키 모양(sk-ant-…)만 지운다(화면 문구 전체에 쓰는 가벼운 판)."""
    return _KEY_SHAPE.sub("[키 가림]", "" if text is None else str(text))


def client_factory(key):
    """실제 Anthropic 연결. 시험은 이 함수를 가짜로 바꾼다."""
    import anthropic
    return anthropic.Anthropic(api_key=key, timeout=CALL_TIMEOUT, max_retries=0)


# ============================================================ 하루 사용량(서버 임시 폴더, 재시작하면 0)
def _today() -> str:
    return datetime.now(KST).date().isoformat()


def _usage_path(base) -> Path:
    return Path(base) / USAGE_FILE


def _load(base) -> dict:
    try:
        u = json.loads(_usage_path(base).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        u = {}
    if not isinstance(u, dict) or u.get("date") != _today():
        u = {"date": _today(), "runs": 0, "calls": 0}
    return u


def _change(base, fn):
    """잠금 + 원자적 저장으로 사용량을 바꾼다. fn(u)가 ClaudeFailed를 내면 저장하지 않는다."""
    from feeguard.memory import atomic_write, file_lock
    Path(base).mkdir(parents=True, exist_ok=True)
    with file_lock(_usage_path(base).with_suffix(".lock"), timeout=10):
        u = _load(base)
        fn(u)
        atomic_write(_usage_path(base), json.dumps(u))
    return u


def usage(base) -> dict:
    return dict(_load(base))


def day_left(base) -> dict:
    u = _load(base)
    return {"runs": max(0, DAY_RUNS - u["runs"]), "calls": max(0, DAY_CALLS - u["calls"])}


def reserve_run(base):
    """실행 1번을 센다(호출 전에). 하루 실행·호출 상한에 걸리면 ClaudeFailed."""
    def fn(u):
        if u["runs"] >= DAY_RUNS:
            raise ClaudeFailed(f"오늘 서버의 Claude 실행 상한({DAY_RUNS}회)을 다 썼습니다")
        if u["calls"] >= DAY_CALLS:
            raise ClaudeFailed(f"오늘 서버의 Claude 호출 상한({DAY_CALLS}회)을 다 썼습니다")
        u["runs"] += 1
    _change(base, fn)


def _count_call(base):
    def fn(u):
        if u["calls"] >= DAY_CALLS:
            raise ClaudeFailed(f"오늘 서버의 Claude 호출 상한({DAY_CALLS}회)에 도달해 호출하지 않음 — 하루 상한")
        u["calls"] += 1
    _change(base, fn)


# ============================================================ 호출 감싸기
_TRANSIENT = ("APITimeoutError", "APIConnectionError", "RateLimitError", "InternalServerError", "OverloadedError", "ServiceUnavailableError")
_STATUS = {400: "요청 오류(400)", 401: "인증 실패(401)", 403: "권한 없음(403)", 404: "모델을 찾지 못함(404)", 413: "요청이 너무 큼(413)",
           429: "호출 한도 초과(429)", 529: "Claude 서버 과부하(529)"}


def safe_reason(e) -> str:
    """오류의 종류와 상태 코드만 쓴 문장(원래 오류 문장은 쓰지 않음)."""
    name = type(e).__name__
    code = getattr(e, "status_code", None)
    if "Timeout" in name or isinstance(e, TimeoutError):
        return f"시간 초과({CALL_TIMEOUT}초)"
    if "Connection" in name or isinstance(e, ConnectionError):
        return "연결 실패"
    if isinstance(code, int):
        return _STATUS.get(code, f"Claude 서버 오류({code})" if code >= 500 else f"호출 실패({code})")
    return f"호출 실패({name})"


def _transient(e) -> bool:
    code = getattr(e, "status_code", None)
    return (type(e).__name__ in _TRANSIENT or isinstance(e, (TimeoutError, ConnectionError))
            or (isinstance(code, int) and (code == 429 or code >= 500)))


class Meter:
    """ClaudeExtractor.client 자리에 들어간다(messages.create만 감쌈, 응답 내용은 바꾸지 않음)."""

    def __init__(self, client, base, progress=None):
        self._client, self.base = client, base
        self.messages = SimpleNamespace(create=self._create)
        self.begin(progress)

    def begin(self, progress=None):
        """새 실행(또는 같은 작업의 다시 검사·승인 재개)마다 실행 1번당 호출 수와 시간을 새로 센다."""
        self.progress, self.calls, self.t0 = progress, 0, time.monotonic()

    def _say(self, msg):
        if self.progress:
            try:
                self.progress(msg)
            except Exception:
                pass

    def _what(self, kw) -> str:
        tool = (kw.get("tools") or [{}])[0].get("name")
        if tool == "record_fee_terms":
            return "계약서(LPA)를 Claude가 읽는 중"
        m = re.search(r"Document id: (\S+)", str((kw.get("messages") or [{}])[0].get("content", "")))
        return f"부속문서 {m.group(1) if m else ''}: 규칙과 Claude가 각각 읽는 중"

    def _create(self, **kw):
        what, fail = self._what(kw), None
        for attempt in range(1 + RETRIES):
            if self.calls >= RUN_CALLS:
                fail = f"실행 1번당 Claude 호출 상한({RUN_CALLS}회)에 도달해 호출하지 않음"
                break
            if time.monotonic() - self.t0 > RUN_SECONDS:
                fail = f"실행 시간 상한({RUN_SECONDS}초)을 넘어 호출하지 않음"
                break
            try:
                _count_call(self.base)
            except ClaudeFailed as e:
                fail = str(e)
                break
            self.calls += 1
            self._say(f"{what}(호출 {self.calls}/{RUN_CALLS})" + (" — 일시 오류로 다시 보냄" if attempt else ""))
            try:
                msg = self._client.messages.create(**kw)
            except Exception as e:                       # 원래 오류는 여기서 버린다(요청 정보가 들어 있을 수 있음)
                fail = safe_reason(e)
                if _transient(e) and attempt < RETRIES:
                    continue
                break
            if what.startswith("계약서"):
                self._say("Claude 답 받음 → 코드가 원문 대조(인용·값·조항) 중")
            else:
                self._say("Claude 답 받음 → 코드가 원문 대조 후 규칙 판독과 비교 중")
            return msg
        raise ClaudeFailed(fail or "호출 실패")             # except 블록 밖에서 내므로 원래 오류가 이어 붙지 않는다


def new_extractor(base, progress=None):
    """제품의 ClaudeExtractor(LPA는 Claude, 부속문서는 규칙·Claude 대조)에 Meter를 끼운다. 키가 없으면 ClaudeFailed."""
    key = get_key()
    if not key:
        raise ClaudeFailed(status()["reason"])
    from feeguard.extract import ClaudeExtractor
    m = model()
    ex = ClaudeExtractor(model=m, api_key=key)
    ex.client = Meter(client_factory(key), base, progress)
    return ex


def failure_reason(e) -> str:
    """LPA 판독 중 밖으로 나온 오류 → 화면에 보일 사유."""
    if isinstance(e, ClaudeFailed):
        return str(e)
    msg = str(e)
    if "record_fee_terms" in msg:
        return "Claude 답 형식 오류: 정해진 도구(record_fee_terms)로 답하지 않음"
    return f"Claude 답을 처리하지 못함({type(e).__name__})"
