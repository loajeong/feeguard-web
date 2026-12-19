"""쉬운 말 설명층 — 화면에만 쓴다(streamlit을 쓰지 않음).

엔진(feeguard/)과 core.py가 만든 값·문구는 바꾸지 않는다. 여기서는 그 값을 읽어 금융 용어를 모르는 사람도 읽을 수 있는
문장을 '추가로' 만든다. 원래의 자세한 문구는 화면의 '자세히' 칸에 그대로 남는다.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

# ============================================================ 합성 펀드 16개 안내
# 출처: feeguard.synth.generate(seed=7)이 만드는 ground_truth.json(심어 둔 오류)과 2026-12-19 웹 처리 코드로 16개를 실제로 돌린 결과.
# 글자: 'form' 계약서 문체, 'docs' 함께 들어 있는 문서, 'planted' 일부러 심어 둔 문제, 'expect' 규칙 판독으로 돌렸을 때 보게 될 것
FUNDS = {
    "F01": {"form": "A", "docs": "본계약만",
            "planted": "2분기 설명되지 않는 추가 청구, 3분기 약정액 부풀림, 4분기 분기 중 투자금 감소 미반영",
            "expect": "확인 필요 3개 분기. 보수가 공제액으로 모두 상쇄돼 실제 청구 차이는 0이고, 차이는 '다음 분기로 넘길 공제액'에서 드러납니다."},
    "F02": {"form": "A", "docs": "본계약 + 사이드레터",
            "planted": "1분기 낮아진 보수율 미적용, 4분기 지난 분기 공제액 이월 누락",
            "expect": "확인 필요 2개 분기, 순 청구 차이 127,602.74달러."},
    "F03": {"form": "A", "docs": "본계약 + 변경계약",
            "planted": "2분기 1년을 360일로 계산, 3분기 수수료 공제를 80%만 적용",
            "expect": "확인 필요 2개 분기. 원인이 각각 하나로 재현됩니다."},
    "F04": {"form": "A", "docs": "본계약 + 핵심인력(키맨) 통지",
            "planted": "1분기 수수료 공제 누락, 2분기 설명되지 않는 청구, 3분기 투자기간 조기 종료 미반영",
            "expect": "확인 필요 3개 분기, 순 청구 차이 662,000.00달러. 2분기는 '원인 미상'으로 사람에게 넘깁니다."},
    "F05": {"form": "A", "docs": "본계약만(성과보수 분배 있음)",
            "planted": "1분기 보수율 오타, 2분기 공제 비율 오류, 3분기 두 가지 오류 겹침, 성과보수 과다 청구",
            "expect": "확인 필요 4건. 성과보수는 1,603,519.72달러 더 청구됐고, 같은 금액을 만드는 설명이 둘이라 원인을 하나로 정하지 않습니다."},
    "F06": {"form": "A", "docs": "본계약만",
            "planted": "2분기 투자기간 뒤 보수 기준 전환 누락(일부러 원인이 헷갈리게 만든 사례)",
            "expect": "확인 필요 1개 분기. 두 가지 설명이 똑같은 금액을 만들어, 프로그램이 하나로 단정하지 않는 모습을 볼 수 있습니다."},
    "F07": {"form": "B", "docs": "본계약 + 사이드레터",
            "planted": "4개 분기 모두 오류(360일 계산·사이드레터 미적용·기준 전환 누락·공제 누락 등)",
            "expect": "대표 시연 펀드. 4개 분기 모두 확인 필요, 순 청구 차이 합계 약 245만 달러(2,448,061.64달러)."},
    "F08": {"form": "B", "docs": "본계약 + 변경계약(성과보수 분배 있음)",
            "planted": "4개 분기 모두 오류(변경계약 미적용 포함) + 성과보수 과다 청구",
            "expect": "확인 필요 5건. 성과보수 4,539,475.57달러 더 청구(원인 후보 둘)."},
    "F09": {"form": "B", "docs": "본계약 + 핵심인력(키맨) 통지",
            "planted": "2분기 낮아진 보수율 미적용, 3분기 수수료 공제를 50%만 적용",
            "expect": "확인 필요 2개 분기, 순 청구 차이 323,198.63달러."},
    "F10": {"form": "B", "docs": "본계약만(성과보수 분배 있음)",
            "planted": "2분기 설립비용 한도 초과분 미차감, 3분기 공제액 이월 누락, 성과보수 덜 청구",
            "expect": "확인 필요 3건. 성과보수는 오히려 1,791,572.54달러 적게 청구됐습니다(운용사에 불리한 오류도 찾아냄)."},
    "F11": {"form": "B", "docs": "본계약만(성과보수 분배 있음)",
            "planted": "1분기 보수율 오타, 과거 분배 기록이 계산과 다름",
            "expect": "확인 필요 2건, 순 청구 차이 30,821.92달러. 과거 분배 기록 차이는 별도 확인 항목으로 표시합니다."},
    "F12": {"form": "B", "docs": "본계약 + 변경계약",
            "planted": "없음(오류 없는 정상 펀드)",
            "expect": "확인 필요 0건. 문제가 없을 때 괜히 문제라고 하지 않는지(오탐 0) 확인하는 사례입니다."},
    "F13": {"form": "C", "docs": "표 형식 본계약만(성과보수 분배 있음)",
            "planted": "성과보수 과다 청구(투자자 최소 수익을 단리로 작게 계산)",
            "expect": "규칙 판독은 표를 못 읽어 '사람 확인 필요'로 멈춥니다. Claude로 읽으면 끝까지 가서 8,022,836.39달러 과다 청구를 찾습니다."},
    "F14": {"form": "C", "docs": "표 형식 본계약만",
            "planted": "없음(오류 없는 정상 펀드)",
            "expect": "규칙 판독은 표를 못 읽어 멈춥니다. Claude로 읽으면 끝까지 가고 차이가 없다고 나와야 정답입니다."},
    "F15": {"form": "A", "docs": "본계약 + 변경계약 2호(1호 없음)",
            "planted": "변경계약 1호가 빠져 있음",
            "expect": "빠진 문서를 알아채고 계산을 보류해야 정답입니다(억지로 계산하지 않음)."},
    "F16": {"form": "B", "docs": "본계약 + 사이드레터(MFN 조항)",
            "planted": "'다른 투자자의 더 좋은 조건을 고를 권리(MFN)'를 썼는지가 문서에 없음",
            "expect": "판단을 보류해야 정답입니다. 아래 '내 문서 올리기'의 F16 예시(확인서 포함)를 올리면 끝까지 갑니다."},
}
FORM_KO = {"A": "문장형 계약서(문체 A)", "B": "문장형 계약서(문체 B)", "C": "표 형식 계약서(문체 C)"}


def fund_title(fid: str) -> str:
    return f"합성 펀드 {fid} · {FORM_KO[FUNDS[fid]['form']]}"


def fund_about(fid: str) -> str:
    f = FUNDS[fid]
    return f"들어 있는 문서: {f['docs']}. 일부러 심어 둔 문제: {f['planted']}. 예상 결과(규칙 판독): {f['expect']}"


# ============================================================ 용어 풀이
GLOSSARY = [
    ("사모펀드·운용사·투자자", "여러 투자자가 돈을 모아 맡기면 운용사(GP)가 굴리는 펀드입니다. 투자자(LP)는 운용사에게 보수를 냅니다."),
    ("관리보수", "운용사가 펀드를 관리해 주는 대가로 매년 받는 돈입니다. 보통 '약정액 × 연 보수율'로 계산합니다."),
    ("성과보수", "펀드가 이익을 내면 운용사가 이익의 일부(예: 20%)를 받는 돈입니다. 투자자가 최소 수익(기준수익률)을 먼저 받은 뒤에 받습니다."),
    ("약정액 · 투자잔액", "약정액은 투자자가 내기로 약속한 총액, 투자잔액은 실제로 투자돼 남아 있는 돈입니다. 투자기간이 끝나면 보통 보수 기준이 약정액에서 투자잔액으로 바뀌어 보수가 줄어듭니다."),
    ("투자기간", "운용사가 새 투자처를 찾는 기간(보통 몇 년)입니다. 이 기간이 끝나면 보수율이 낮아지거나 기준이 바뀝니다."),
    ("상계(수수료 공제)", "운용사가 투자한 회사에서 따로 받은 수수료를 관리보수에서 빼 주는 것입니다. 다 못 빼면 다음 분기로 넘깁니다(이월)."),
    ("본계약(LPA)", "펀드의 기본 계약서입니다. 보수 조건이 여기에 적혀 있습니다."),
    ("변경계약 · 사이드레터 · 통지", "변경계약은 나중에 본계약을 고친 문서, 사이드레터는 특정 투자자에게만 따로 약속한 조건, 통지는 핵심 인력 이탈 같은 사건을 알리는 문서입니다."),
    ("MFN", "다른 투자자가 더 좋은 조건을 받으면 나도 그 조건을 고를 수 있는 권리입니다. 썼는지 안 썼는지 문서로 확인해야 계산할 수 있습니다."),
    ("승인(조건표 승인)", "프로그램이 계약서에서 읽은 조건이 맞는지 사람이 확인하는 단계입니다. 사람이 승인해야 계산을 시작합니다."),
    ("질의서 초안", "운용사에 '왜 이렇게 청구했나요?'라고 물어볼 영문 편지의 초안입니다. 이 프로그램은 보내지 않습니다."),
]


# ============================================================ 원인 풀이(엔진의 원인 이름 → 쉬운 말)
CAUSE_PLAIN = {
    "투자기간 종료 후에도 약정액 기준으로 계산 (기준 전환 누락)":
        "투자기간이 끝나면 보수를 '실제 투자된 돈' 기준으로 줄여 계산해야 하는데, 계속 '약속한 총액(약정액)' 기준으로 계산함",
    "투자기간 종료 후 인하 요율 미반영": "투자기간이 끝나면 낮아지는 보수율이 있는데, 예전의 높은 보수율로 계산함",
    "연 365일이 아닌 360일 기준으로 계산": "1년을 365일이 아니라 360일로 쳐서 계산함(그만큼 보수가 커짐)",
    "포트폴리오 수수료 상계 누락": "운용사가 투자한 회사에서 받은 수수료를 보수에서 빼 줘야 하는데 빼지 않음",
    "상계 비율을 50%로 적용": "수수료를 보수에서 빼 주는 비율을 계약서와 다르게 50%로 적용함",
    "상계 비율을 80%로 적용": "수수료를 보수에서 빼 주는 비율을 계약서와 다르게 80%로 적용함",
    "상계 비율을 100%로 적용": "수수료를 보수에서 빼 주는 비율을 계약서와 다르게 100%로 적용함",
    "전 분기 미사용 상계 이월액 누락": "지난 분기에 다 못 빼고 넘겨 둔 공제액을 이번 분기에 빼 줘야 하는데 빠뜨림",
    "사이드레터의 이 투자자 전용 조건 미반영": "이 투자자에게만 따로 약속한 조건(사이드레터, 예: 더 낮은 보수율)을 적용하지 않음",
    "변경계약의 조건 변경 미반영": "나중에 고친 계약 내용(변경계약)을 적용하지 않음",
    "키맨 사건에 따른 투자기간 조기 종료 미반영": "핵심 운용 인력이 떠나 투자기간이 일찍 끝났는데, 그것을 반영하지 않음",
    "설립비용 한도 초과분을 관리보수에서 차감하지 않음": "펀드 설립비용이 한도를 넘은 만큼 보수에서 빼야 하는데 빼지 않음",
    "분기 중 투자잔액 변동(회수·상각)을 반영하지 않고 분기 초 잔액으로 계산":
        "분기 중간에 투자금이 줄었는데(회수·손실 처리), 분기 초 금액 그대로 보수를 계산함",
    "기준수익률을 복리가 아닌 단리로 계산":
        "운용사가 성과보수를 받기 전에 투자자에게 먼저 줘야 할 최소 수익을 복리가 아닌 단리로 작게 계산함(그래서 성과보수가 커짐)",
    "기준수익률·캐치업 순서와 무관하게 누적 이익의 성과보수율만큼 청구":
        "'투자자 최소 수익 먼저, 그다음 운용사 몫'이라는 순서를 무시하고 전체 이익에 성과보수율을 그대로 곱함",
    "GP 캐치업 구간을 건너뜀(성과보수 과소 청구)": "운용사가 받을 수 있는 '따라잡기(캐치업)' 몫을 빠뜨려 성과보수를 오히려 적게 청구함",
}


def cause_plain(candidate: str) -> str:
    """원인 후보 하나(여러 원인이 ' + '로 이어질 수 있음) → 쉬운 말. 모르는 원인은 원래 문구 그대로."""
    parts = [p.strip() for p in str(candidate).split(" + ") if p.strip()]
    return " 그리고 ".join(CAUSE_PLAIN.get(p, p) for p in parts)


# ============================================================ 숫자
def _d(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None


def usd(v) -> str:
    d = _d(v)
    return "" if d is None else f"{abs(d):,.2f}달러"


def _quarter_ko(period: str) -> str:
    """'2026Q1' → '2026년 1분기'."""
    p = str(period or "")
    return f"{p[:4]}년 {p[-1]}분기" if len(p) == 6 and p[4] == "Q" else p


# ============================================================ 지금 상태 한 줄
def status_line(view: dict) -> tuple[str, str]:
    """(색, 문장). 색은 success·warning·info·error 중 하나."""
    s = view.get("status")
    if view.get("fund_changed"):
        return "warning", "**멈춤 — 올린 계약서의 펀드가 처음과 달라졌습니다.** 아래 [같은 파일로 새 작업 시작]으로 새로 시작해 주세요."
    if view.get("inputs_changed"):
        return "info", "**자료가 바뀌었습니다.** [자료 추가 후 다시 검사]를 눌러야 바뀐 자료로 다시 검사합니다."
    blockers = [i for i in ((view.get("pending") or {}).get("issues") or []) if i.get("level") == "blocker"]
    if s == "awaiting_approval" and blockers:
        return "warning", (f"**프로그램이 스스로 정하지 못한 부분이 {len(blockers)}건 있어 사람 판단을 기다립니다(판단 보류).** "
                           "아래 빨간 '판단 보류' 줄에 이유가 있습니다. 근거가 있으면 칸에 적어 승인하고, 없으면 '보류'를 골라 운용사에 자료를 요청하세요. "
                           "억지로 계산하지 않는 것이 맞는 동작입니다.")
    if s == "awaiting_approval":
        return "info", ("**지금은 사람이 확인할 차례입니다(승인 대기).** 프로그램이 계약서에서 읽은 보수 조건을 아래 표에서 확인하고, "
                        "맞으면 '승인'을 고른 뒤 [결정 제출]을 눌러 주세요. 승인해야 계산을 시작합니다.")
    if s == "done":
        return "success", ("**검사가 끝났습니다.** 아래 '한눈에 보기'에서 결과를 확인하세요. 결과와 운용사 질의서는 초안이며, "
                           "아무 데도 보내지 않습니다.")
    if s == "awaiting_documents":
        return "warning", ("**자료가 모자라 멈췄습니다(자료 대기).** 검토 기간에 있어야 할 분기 보고서가 빠져 있어, "
                           "받은 것만으로 '완료'라고 하지 않고 기다립니다.")
    if s == "needs_human":
        return "warning", "**프로그램이 스스로 정할 수 없어 사람에게 넘겼습니다(보류).** 아래 이유와 자료 요청서를 확인하세요."
    if s == "stopped_input":
        return "warning", "**입력값이 문서와 맞지 않아 계산하지 않고 멈췄습니다.** 아래 이유를 확인해 주세요."
    if s == "claude_hold":
        return "warning", ("**Claude에게서 계약서 판독 결과를 받지 못해 멈췄습니다.** 계산하지 않았습니다. "
                           "아래 버튼으로 규칙 판독으로 다시 하거나 Claude로 다시 시도할 수 있습니다.")
    if s == "rejected":
        return "warning", "**반려했습니다.** 다시 하려면 위에서 사례를 골라 새로 시작하세요."
    if s == "failed":
        return "error", "**저장 중 문제가 생겼습니다.** 위에서 사례를 골라 새로 시작해 주세요."
    return "info", "아직 실행 전입니다."


# ============================================================ 결과 한눈에 보기
ROW_PLAIN = {"총 관리보수": "보수 총액", "상계 적용액": "보수에서 빼 준 수수료(공제)", "순 관리보수": "실제 청구한 관리보수",
             "상계 이월 잔액(분기 말)": "다음 분기로 넘길 공제액"}


def _iga(word: str) -> str:
    """'이/가' 고르기: 괄호 앞 마지막 글자에 받침이 있으면 '이', 없으면 '가'."""
    w = str(word).split("(")[0].strip() or str(word)
    ch = w[-1]
    if "가" <= ch <= "힣":
        return word + ("이" if (ord(ch) - 0xAC00) % 28 else "가")
    return word + "이(가)"


def _diff_phrase(row: dict) -> str:
    d = _d(row.get("diff"))
    name = ROW_PLAIN.get(row.get("label"), row.get("label"))
    if d is None or d == 0:
        return ""
    if row.get("label") == "상계 이월 잔액(분기 말)":
        return f"{_iga(name)} 계약대로보다 {usd(d)} {'많이' if d > 0 else '적게'} 남음"
    return f"{_iga(name)} 계약대로보다 {usd(d)} {'많음' if d > 0 else '적음'}"


def quarter_line(q: dict) -> str:
    """분기 하나를 한 문단으로."""
    head = f"**{_quarter_ko(q.get('period'))}**"
    if not q.get("flag") and not q.get("integrity"):
        return f"{head} — ✅ 계약서대로 계산한 금액과 같습니다."
    rows = q.get("rows") or []
    net = next((r for r in rows if r.get("label") == "순 관리보수"), None)
    phrases = [p for p in (_diff_phrase(r) for r in rows if r.get("flag")) if p]
    lead = phrases[0] if phrases else "보고서 안의 숫자끼리 맞지 않습니다"
    if net is not None and net.get("flag"):
        lead = _diff_phrase(net)
    phrases = [p for p in phrases if p != lead]
    text = f"{head} — ⚠️ {lead}" + (f" (그 밖에: {', '.join(phrases)})" if phrases else "") + "."
    s, cs = q.get("diagnosis"), q.get("candidates") or []
    if s == "explained" and cs:
        text += f"  \n추정 원인: {cause_plain(cs[0])}. (이렇게 계산하면 운용사 청구액이 그대로 나옵니다. 확정은 아님)"
    elif s == "ambiguous" and cs:
        text += ("  \n원인 후보가 여럿이라 하나로 정하지 않았습니다: "
                 + " / 또는 ".join(f"{cause_plain(c)}" for c in cs) + ".")
    elif s == "unexplained":
        text += "  \n원인: 프로그램이 아는 실수 유형으로는 설명되지 않습니다 → 담당자가 직접 확인해야 합니다."
    return text


def carry_line(c: dict) -> str:
    head = f"**성과보수(분배일 {c.get('date')})**"
    d = _d(c.get("diff"))
    if not c.get("flag") and not c.get("history_flag"):
        return f"{head} — ✅ 계약서대로 계산한 금액({usd(c.get('expected'))})과 같습니다."
    if d is not None and d != 0:
        text = (f"{head} — ⚠️ 운용사가 {usd(c.get('billed'))}를 청구했는데, 계약서대로면 {usd(c.get('expected'))}입니다. "
                f"{usd(d)} {'더' if d > 0 else '덜'} 청구했습니다.")
    else:
        text = f"{head} — 금액은 같습니다."
    cs = c.get("candidates") or []
    if c.get("diagnosis") == "explained" and cs:
        text += f"  \n추정 원인: {cause_plain(cs[0])}. (확정은 아님)"
    elif c.get("diagnosis") == "ambiguous" and cs:
        text += "  \n원인 후보가 여럿이라 하나로 정하지 않았습니다: " + " / 또는 ".join(cause_plain(x) for x in cs) + "."
    elif c.get("diagnosis") == "unexplained" and c.get("flag"):
        text += "  \n원인: 프로그램이 아는 실수 유형으로는 설명되지 않습니다 → 담당자 확인 필요."
    if c.get("history_flag"):
        text += "  \n과거 분배 기록이 계산과 다릅니다(따로 확인할 항목)."
    return text


def summary_lines(view: dict) -> list[str]:
    """결과 맨 위 '한눈에 보기' 문장들."""
    qs = view.get("quarters") or []
    sm = view.get("summary") or {}
    bad = [q for q in qs if q.get("flag") or q.get("integrity")]
    out = []
    if qs:
        out.append(f"검사한 분기 {len(qs)}개 중 **{len(bad)}개 분기**에서 운용사 청구액이 계약서대로 다시 계산한 금액과 달랐습니다."
                   if bad else f"검사한 분기 {len(qs)}개 모두 운용사 청구액이 계약서대로 계산한 금액과 같았습니다. ✅")
    net = _d(sm.get("net_fee_overbilled_total"))
    if net is not None and net != 0:
        out.append(f"관리보수를 계약서보다 **{usd(net)} {'더' if net > 0 else '덜'}** 청구했습니다(검토 기간 합계).")
    elif bad:
        out.append("실제 청구한 관리보수 합계는 계약서대로와 같지만, 공제액 등 다른 항목이 다릅니다(아래 분기별 설명 참고).")
    cf = _d(sm.get("carryforward_shortfall_end"))
    if cf is not None and cf != 0:
        out.append(f"앞으로 보수에서 빼 줘야 할 공제액이 {usd(cf)} {'적게' if cf > 0 else '많이'} 남아 있습니다"
                   "(아직 돈이 나간 것은 아니지만 나중에 덜 공제받게 됨).")
    for c in view.get("carries") or []:
        d = _d(c.get("diff"))
        if d is not None and d != 0:
            out.append(f"성과보수를 계약서보다 **{usd(d)} {'더' if d > 0 else '덜'}** 청구했습니다(분배일 {c.get('date')}).")
    if bad or any(c.get("flag") for c in view.get("carries") or []):
        out.append("이 금액은 '확정된 손해'가 아니라 계약서 기준으로 다시 계산한 금액과의 차이입니다. 운용사의 답을 받아야 확정되므로, "
                   "프로그램은 운용사에 물어볼 질의서 초안까지만 만듭니다.")
    return out


# ============================================================ 작업 기록의 단계 이름
STAGE_KO = {"plan": "계획 세우기", "collect": "자료 읽기", "extract": "계약 조건 뽑기", "verify": "원문과 맞춰 보기",
            "resolve": "적용할 조건 정하기", "approve": "사람 승인", "compute": "계산", "reconcile": "청구액과 비교",
            "diagnose": "원인 찾기", "report": "보고서 작성", "intake": "자료 확인", "publish": "결과 저장"}


def stage_ko(stage) -> str:
    return STAGE_KO.get(str(stage), str(stage or ""))
