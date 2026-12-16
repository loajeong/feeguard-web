"""FeeGuard — 사모펀드 보수 검증 에이전트."""
__version__ = "3.3.0"
# 계산 규칙 버전: 보수·워터폴·판독 규칙이 바뀌면 올린다. 승인 재사용 조건에 들어간다(규칙이 바뀌면 예전 승인을 그대로 쓰지 않음).
RULES_VERSION = "3.5.0"   # v3.4 항목 3: 분배 잔액 배정 정책·수정값의 실제 적용일 검사·반올림 조항 보류 → 3.4.0 이전 승인은 자동 재사용하지 않음
#                           (3.4.0: 투자자·클래스 대조 규칙과 MFN 확인서의 대상·확인일·증명 기간 판독 규칙 변경)
                          # (v3.3: 판단 보류 해소 규칙(메모 불가 항목 확대)·MFN 판정 규칙 변경)


def code_fingerprint() -> str:
    """이 패키지(feeguard/*.py) 소스의 지문. 평가 결과·웹 재생 화면이 어느 코드로 만들어졌는지 대조하는 데 쓴다(v3.1, 평가자 보완 ⑧)."""
    import hashlib
    from pathlib import Path
    h = hashlib.sha256()
    for p in sorted(Path(__file__).resolve().parent.glob("*.py")):
        h.update(p.name.encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def build_info() -> dict:
    from datetime import datetime
    return {"version": __version__, "rules_version": RULES_VERSION, "code_fingerprint": code_fingerprint(),
            "created": datetime.now().isoformat(timespec="seconds")}
