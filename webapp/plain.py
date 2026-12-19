"""쉬운 말 설명층 — 화면에만 쓴다(streamlit을 쓰지 않음).

엔진(feeguard/)과 core.py가 만든 값·문구는 바꾸지 않는다. 여기서는 그 값을 읽어 금융 용어를 모르는 사람도 읽을 수 있는
문장을 '추가로' 만든다. 원래의 자세한 문구는 화면의 '자세히' 칸에 그대로 남는다.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from webapp.display import field_value, reader_label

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
    "F16": {"form": "B", "docs": "본계약 + 사이드레터(더 좋은 조건을 고를 권리 조항)",
            "planted": "'다른 투자자의 더 좋은 조건을 고를 권리'를 썼는지가 문서에 없음",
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


# ============================================================ P: 엔진 문장 → 쉬운 문장 (화면에만 씀)
# 엔진(feeguard/)과 core.py가 만든 문장의 '틀'을 알아보고, 그 안의 바뀌는 부분(분기·금액·날짜·개수·조항·파일 이름·이름)을
# 글자 그대로 꺼내 쉬운 문장에 끼워 넣는다. 틀에 맞지 않으면 원래 문장을 그대로 돌려준다(지어내지 않음).
# 원래 문장은 화면의 '원래 문장 보기' 칸에 그대로 남는다. 빼는 것은 내부 번호(지문 해시·도구 번호·모델 ID·issue_id·
# 검색 방식 이름·검증 단계 번호)뿐이다.
TOOL_KO = {"Orchestrator": "작업 계획", "T1 문서읽기": "문서 읽기", "T1 보고서읽기": "분기 보고서 읽기", "T2 조항검색": "조항 찾기 준비",
           "T3 조건추출": "계약 조건 뽑기", "T6 인용검증": "원문과 맞춰 보기", "T6 적용조건": "적용할 조건 정하기",
           "Memory": "이전 승인 기록 확인", "Human-in-the-loop": "사람 확인", "T4 보수계산(Python)": "관리보수 다시 계산",
           "T5 대조(Python)": "청구액과 비교", "원인 진단(가설 재계산)": "원인 찾기", "T4 워터폴(Python)": "성과보수 다시 계산",
           "독자 장부(Python)": "기간 합계 계산", "T7 보고서": "보고서 작성"}


def tool_ko(tool) -> str:
    t = str(tool or "")
    return TOOL_KO.get(t, t)


class _Unknown(Exception):
    pass


_RULES: list = []


def _rule(pat):
    def deco(fn):
        _RULES.append((re.compile(pat, re.S), fn))
        return fn
    return deco


def _conv(s: str) -> str:
    for pat, fn in _RULES:
        m = pat.fullmatch(s)
        if m:
            return fn(m)
    raise _Unknown(s)


def say(text) -> str:
    """엔진 문장 → 쉬운 문장. 틀에 없으면 원래 문장 그대로."""
    s = "" if text is None else str(text)
    if not s.strip():
        return s
    try:
        return _conv(s)
    except _Unknown:
        return s


def known(text) -> bool:
    """변환표가 이 문장을 (모든 부분까지) 알아보는지."""
    s = "" if text is None else str(text)
    if not s.strip():
        return True
    try:
        _conv(s)
        return True
    except _Unknown:
        return False


def _doc(x) -> str:
    return f"「{str(x).strip()}」"


def _docs(s) -> str:
    return ", ".join(_doc(p) for p in str(s).split(", ") if p.strip())


def _join(parts, sep, conv) -> str:
    return sep.join(conv(p) for p in parts)


def _same(m):
    return m.group(0)


# ------------------------------------------------------------ 이미 쉬운 말인 문장(core.py·claude_read.py가 웹용으로 쓴 안내)
_IDENT = [
    r"승인 대기", r"반려", r"반려됨", r"저장 실패", r"실행 전", r"자료 대기\(계산·승인 요청 없음\)", r"보류·사람 확인 필요",
    r"입력 확인 필요\(계산하지 않음\)", r"결과 초안 · 조건만 승인됨 · 결과 발행 승인 전", r"자료 바뀜 · 다시 검사 전",
    r"펀드 ID 바뀜 · 새 작업 필요", r"Claude 판독 보류\(계산하지 않음\)", r"Claude\((?:Opus|Sonnet) [\d.]+\)", r"규칙", r"승인자 수정",
    r"판독 기록 없음", r"해당 없음\(승인자 입력값\)", r"확인 안 됨",
    r"승인 대기: 조건표와 근거를 확인하고 결정해 주세요\.", r"자료 대기: 필요한 자료를 넣은 뒤 다시 검사해 주세요\.",
    r"같은 요청은 이미 처리했습니다\.", r"작업 공간과 실행 자료를 지웠습니다\.",
    r"새 업로드 작업을 만들었습니다\. 계약 문서와 분기 보고서를 올린 뒤 \[실행\]을 누르세요\.",
    r"\d{4}Q\d 분기 보고서를 넣었습니다\. \[자료 추가 후 다시 검사\]를 눌러 주세요\.",
    # _next_step·CHANGED_*·CLAUDE_HOLD_NEXT·PENDING_CHANGED (core.py)
    r"조건표와 근거 원문을 확인하고 승인·보류·반려 중 하나를 고르세요\.", r"\[자료 추가 후 다시 검사\]를 누르세요\.",
    r"내부 검토 메모와 영문 질의서 초안을 확인하세요\. 질의서는 초안이며 이 도구는 발송하지 않습니다\. 결과 발행 승인\(내부 확정\)은 이 화면에서 하지 않습니다\.",
    r"\[\d{4}Q\d 보고서 넣기\]를 누른 뒤 \[자료 추가 후 다시 검사\]를 누르세요\.", r"아래 필요한 자료를 올린 뒤 \[자료 추가 후 다시 검사\]를 누르세요\.",
    r"자료 요청서 초안을 확인하고, 자료를 보완해 \[자료 추가 후 다시 검사\]를 누르세요\.",
    r"중단 이유를 확인하세요\. .*", r"중단 이유를 확인하고 입력 문서를 고친 뒤 \[자료 추가 후 다시 검사\]를 누르세요\.",
    r"반려된 결과입니다\. 다시 하려면 \[새로 시작\]을 누르세요\.", r"상태를 확인한 뒤 \[새로 시작\]으로 다시 해 보세요\.",
    r"Claude 판독을 받지 못해 계산하지 않았습니다\. 규칙 판독 결과로 자동으로 바꾸지 않습니다 → .*",
    r"자료가 바뀌었습니다 → \[결정 제출\]을 누르면 .*", r"이전 검사 뒤에 자료가 바뀌었습니다.*",
    r"실행 뒤 계약서가 바뀌어 펀드 ID가 .*", r"분기 보고서를 올린 뒤 \[자료 추가 후 다시 검사\] 버튼을 누르세요",
    # Claude 호출 실패 사유(claude_read.safe_reason) · 상한 · 키 없음
    r"시간 초과\(\d+초\)", r"연결 실패", r"(?:요청 오류|인증 실패|권한 없음|모델을 찾지 못함|요청이 너무 큼|호출 한도 초과|Claude 서버 과부하|Claude 서버 오류|호출 실패)\(\w+\)",
    r"Claude 답을 처리하지 못함\(\w+\)", r"오늘 서버의 Claude (?:실행|호출) 상한\(\d+회\)을 다 썼습니다", r"오늘 서버의 Claude 실행·호출 상한을 다 썼습니다",
    r"이 방문에서 쓸 수 있는 Claude 실행 \d+회를 다 썼습니다", r"서버에 API 키가 설정되지 않아 Claude로 읽기를 쓸 수 없습니다\(규칙 판독은 쓸 수 있음\)\.",
    # 웹 입력 검사(core.WebError) — 처음부터 쉬운 말로 쓴 안내
    r"승인자 이름을 입력해 주세요\(\d+자 이내\)\.", r"승인·보류·반려 중 하나를 골라 주세요\.", r"수정할 조건을 목록에서 골라 주세요\.",
    r"투자자 이름을 입력해 주세요\.", r"이 작업은 지금 실행 중입니다\. 끝날 때까지 기다려 주세요\.",
    r"이 작업은 이미 실행했습니다\. .*", r"이미 완료된 결과입니다\. .*", r"이 버튼은 장면 3에서만 쓸 수 있습니다\.",
    r"지금은 승인 대기 중인 요청이 없습니다\.", r"이미 새 실행으로 바뀐 승인 요청입니다\. .*", r"이 실행 번호는 이 작업의 것이 아닙니다 → 처리하지 않았습니다\.",
    r"실행 중 오류가 났습니다\(\w+\)\. 입력 문서를 확인한 뒤 새로 시작해 주세요\.",
    r"Claude로 읽기는 (?:계약 문서|문서당) .*", r"계약 문서와 분기 보고서를 먼저 올려 주세요\(둘 다 1개 이상\)\.",
    r"의뢰 기간의 시작일과 종료일을 모두 입력해 주세요.*", r"MFN 행사 여부\(행사함/행사 안 함\)를 골라 주세요\.",
]
for _p in _IDENT:
    _rule(_p)(_same)


@_rule(r"(?P<head>.+?) → 규칙 판독으로 해 보거나, 아래 '저장된 실제 호출 결과'\(합성 (?P<n>\d+)개 펀드 실제 호출 기록\)를 보세요\.")
def _r_limit_hint(m):
    return f"{_conv(m['head'])} → 규칙 판독으로 해 보거나, 아래 '저장된 실제 호출 결과'(합성 {m['n']}개 펀드 실제 호출 기록)를 보세요."


@_rule(r"(?P<label>계약 문서|분기 보고서|MFN 근거 자료) (?P<verb>올림|뺌): (?P<rest>.+)")
def _r_upload(m):
    label = "권리 행사 확인 자료" if m["label"] == "MFN 근거 자료" else m["label"]
    return f"{label}를 {'올렸습니다' if m['verb'] == '올림' else '뺐습니다'}: {m['rest']}"


# ------------------------------------------------------------ 상태 한 줄(S.msg) · 판정 이유(explain.reason)
@_rule(r"상태: Claude 판독 보류\(계산하지 않음\) — (?P<why>.+)\. 규칙 판독 결과로 바꾸지 않았습니다\.")
def _r_msg_hold(m):
    return f"Claude 판독 보류: {_conv(m['why'])}. 계산하지 않았고, 규칙 판독 결과로 바꾸지 않았습니다."


@_rule(r"상태: (?P<label>.+)")
def _r_msg_state(m):
    return f"상태: {_conv(m['label'])}"


_LABELS = ("결과 초안 · 조건만 승인됨 · 결과 발행 승인 전", "자료 대기(계산·승인 요청 없음)", "보류·사람 확인 필요", "입력 확인 필요(계산하지 않음)",
           "반려", "승인 대기", "저장 실패", "Claude 판독 보류(계산하지 않음)")


@_rule(r"(?P<label>" + "|".join(re.escape(x) for x in _LABELS) + r") — (?P<rest>.+?)(?: · (?P<q>\d{4}Q\d) 총 관리보수 재계산 (?P<v>\S+))?")
def _r_reason(m):
    out = f"{m['label']} — {_conv(m['rest'])}"
    if m["q"]:
        out += f" · {m['q']} 보수 총액 다시 계산: {m['v']}"
    return out


@_rule(r"질의서 작성 완료")
def _r_letter_done(m):
    return "질의서 작성을 마쳤습니다"


# ------------------------------------------------------------ 계획(작업 계획)
@_rule(r"(?P<f>\S+): 계약 문서 (?P<n>\d+)개\((?P<d>.*)\), 분기 보고서 (?P<k>\d+)개 확인 → 계획: 문서 읽기 → 조건 추출·3단 검증 → 사람 승인 → "
       r"분기별 재계산·대조·원인 진단 → 기간 영향 집계 → 질의서")
def _r_plan(m):
    return (f"{m['f']}: 계약 문서 {m['n']}개({_docs(m['d'])})와 분기 보고서 {m['k']}개를 확인했습니다. 할 일 순서: 문서 읽기 → "
            "계약 조건 뽑기와 3단계 확인 → 사람 승인 → 분기마다 다시 계산·청구액과 비교·원인 찾기 → 기간 전체 영향 합계 → 질의서 작성")


@_rule(r"의뢰 범위\(실행 시작 시 고정\): (?P<a>[\d\-]+)~(?P<b>[\d\-]+) · 투자자 (?P<i>.+?) · 예상 분기 (?P<q>.+?) · 필수 자료 (?P<n>\d+)건 · "
       r"변경계약 확인 상태: (?P<s>.*)")
def _r_scope_fixed(m):
    return (f"검토 범위를 실행을 시작할 때 고정했습니다: {m['a']}~{m['b']} · 투자자 {m['i']} · 있어야 할 분기 {m['q']} · "
            f"꼭 있어야 할 자료 {m['n']}건 · 변경계약 확인 상태: {m['s']}")


@_rule(r"의뢰 범위 미지정 — 받은 보고서의 분기만 검사함\. (?P<h>.*)")
def _r_scope_none(m):
    return f"검토 기간을 정하지 않아, 받은 보고서의 분기만 검사합니다. ({m['h']})"


@_rule(r"입력 부족: 계약 문서·분기 보고서가 모두 있어야 함 → 종료")
def _r_no_input(m):
    return "계약 문서와 분기 보고서가 모두 있어야 합니다 → 멈췄습니다."


_REV_WHY = {"이 보류·중단·반려로 끝남(웹: 자료 추가 후 다시 검사)": "이 보류·중단·반려로 끝나 [자료 추가 후 다시 검사]를 눌렀습니다",
            "이 승인 대기 중 입력 변경으로 무효화됨": "이 승인을 기다리는 동안 자료가 바뀌어 무효가 됐습니다",
            "이 자료 대기로 끝남(recheck)": "이 자료 대기로 끝나 다시 검사했습니다"}


@_rule(r"차수 (?P<r>\d+): 이전 실행 (?P<id>[A-Za-z0-9_\-]+?)(?P<why>이 .+) → 처음부터 다시 수집·판단")
def _r_revision(m):
    if m["why"] not in _REV_WHY:
        raise _Unknown(m[0])
    return f"{m['r']}번째 검사: 이전 실행({m['id']}){_REV_WHY[m['why']]} → 처음부터 다시 자료를 읽고 판단합니다."


# ------------------------------------------------------------ 자료 읽기
_KIND_DOC = {"LPA": "본계약", "변경계약": "변경계약", "사이드레터": "사이드레터", "통지": "통지", "미분류": "종류를 모르는 문서"}
_DOC_ITEM = re.compile(r"(?P<d>.+?)=(?P<k>LPA|변경계약|사이드레터|통지|미분류)\((?P<n>\d+)개 조항, (?P<p>\d+)쪽\)")


@_rule(r"(?:.+?=(?:LPA|변경계약|사이드레터|통지|미분류)\(\d+개 조항, \d+쪽\))(?: / .+?=(?:LPA|변경계약|사이드레터|통지|미분류)\(\d+개 조항, \d+쪽\))*")
def _r_doclist(m):
    items = []
    for part in m[0].split(" / "):
        x = _DOC_ITEM.fullmatch(part)
        if not x:
            raise _Unknown(m[0])
        items.append(f"{_doc(x['d'])} {_KIND_DOC[x['k']]}({x['n']}개 조항, {x['p']}쪽)")
    return "문서를 읽었습니다: " + ", ".join(items)


@_rule(r"LPA 조항 색인 생성: 하이브리드 검색 \[[^\]]*\]")
def _r_index(m):
    return "본계약의 조항을 찾기 쉽게 목록(색인)을 만들었습니다."


@_rule(r"의뢰 범위 대조: 예상 분기 (?P<q>.+) = 받은 분기\(누락·범위 밖 없음\)")
def _r_intake_ok(m):
    return f"검토 범위에 있어야 할 분기 {m['q']}를 모두 받았습니다(빠진 분기·범위 밖 분기 없음)."


@_rule(r"분기 보고서 PDF (?P<n>\d+)개에서 숫자 읽기 완료: (?P<q>.+)")
def _r_stmt_read(m):
    return f"분기 보고서 PDF {m['n']}개에서 숫자를 읽었습니다: {m['q']}"


@_rule(r"보고서 귀속 확인: 펀드·투자자·통화\(USD\) 일치, 중복 없음, 기간 연속 \((?P<p>.+)\)")
def _r_attr_ok(m):
    return f"보고서가 모두 이 펀드·이 투자자·같은 통화(USD, 미국 달러)의 것이고, 겹치는 분기 없이 기간이 이어집니다({m['p']})."


@_rule(r"줄 단위 판독: (?P<n>\d+)줄 모두 분류\(숫자가 있는 미판독 줄 0\)(?:, 숫자 없는 미판독 문장 (?P<k>\d+)건은 내부 메모에 표시)?")
def _r_lines(m):
    out = f"보고서 {m['n']}줄을 한 줄씩 모두 분류했습니다(숫자가 있는데 못 읽은 줄 0)"
    if m["k"]:
        out += f", 숫자가 없는 못 읽은 문장 {m['k']}건은 내부 메모에 적었습니다"
    return out + "."


@_rule(r"의뢰 범위 (?P<a>\d{4}Q\d(?:, \d{4}Q\d)*) 중 받은 분기 (?P<b>.*?) → (?P<rest>자료 대기: .+)")
def _r_intake_wait_ev(m):
    return f"검토 범위 {m['a']} 중 받은 분기는 {m['b'] or '없음'}입니다 → {_conv(m['rest'])}"


@_rule(r"자료 대기: (?P<items>.+?) — 의뢰 범위 (?P<a>[\d\-]+)~(?P<b>[\d\-]+) 중 받지 않은 분기 → 계산·승인 요청 없이 대기\. (?P<tail>.+)")
def _r_wait(m):
    return (f"자료를 기다립니다: 검토 범위 {m['a']}~{m['b']} 중 {m['items']}를 받지 못했습니다. 계산하지 않고, 승인도 요청하지 않고 "
            f"기다립니다. {_conv(m['tail'])}")


@_rule(r"보고서 귀속·중복·기간 확인 실패 → 계산하지 않고 종료: (?P<r>.+)")
def _r_attr_fail(m):
    return f"보고서의 펀드·투자자·분기를 확인하다 문제가 있어 계산하지 않고 멈췄습니다: {m['r']}"


@_rule(r"입력 문서 확인 필요: (?P<r>.+)")
def _r_input_check(m):
    return f"입력 문서를 확인해야 합니다: {m['r']}"


@_rule(r"보고서 필수 항목을 읽지 못함 → 종료: (?P<r>.+)")
def _r_stmt_fail(m):
    return f"보고서에 꼭 있어야 할 항목을 읽지 못해 멈췄습니다: {m['r']}"


# ------------------------------------------------------------ 계약 조건 뽑기 · 원문과 맞춰 보기
def _reader(x: str) -> str:
    x = x.strip()
    if x.startswith("offline-rules"):
        tail = x[len("offline-rules"):].strip()
        return "규칙" + (tail.replace("(문체 A·B 전용)", "(문체 A·B 계약서 전용)") if tail else "")
    if x.startswith("claude:"):
        return reader_label(x)
    raise _Unknown(x)


@_rule(r"\[시도 (?P<a>\d+)\] (?P<d>.+?): (?P<x>\d+)/(?P<y>\d+)개 항목 추출 \(추출기: (?P<e>.+)\)")
def _r_extract(m):
    return f"{m['a']}번째 시도: {_doc(m['d'])}에서 계약 조건 {m['x']}/{m['y']}개를 읽었습니다(읽은 주체: {_reader(m['e'])})."


_BITS = [(re.compile(r"수신인"), lambda x: "받는 사람"), (re.compile(r"MFN 없음"), lambda x: "더 좋은 조건을 고를 권리 조항 없음"),
         (re.compile(r"MFN 있음"), lambda x: "더 좋은 조건을 고를 권리 조항 있음"), (re.compile(r"시행일 (\S+)"), lambda x: f"효력 시작일 {x[1]}"),
         (re.compile(r"참조 (\[.*\])"), lambda x: f"언급한 변경계약 번호 {x[1]}"), (re.compile(r"요율 (\d+)건"), lambda x: f"보수율 {x[1]}건"),
         (re.compile(r"종료일 (\S+)"), lambda x: f"투자기간 종료일 {x[1]}"), (re.compile(r"못 읽은 문장 (\d+)건"), lambda x: f"못 읽은 문장 {x[1]}건")]


def _bit(b: str) -> str:
    for pat, fn in _BITS:
        x = pat.fullmatch(b)
        if x:
            return fn(x)
    raise _Unknown(b)


STATUS_PLAIN = {"두 판독이 같음": "규칙과 Claude가 읽은 결과가 같음", "두 판독이 다름": "규칙과 Claude가 읽은 결과가 다름",
                "규칙은 읽지 못하고 Claude만 읽음": "규칙으로는 못 읽고 Claude만 읽음",
                "규칙만 읽고 Claude는 읽지 않음": "규칙으로는 읽었지만 Claude는 읽지 않음",
                "Claude 판독 중 원문 대조를 통과하지 못한 값이 있음(받지 않음)": "Claude가 읽은 값 중 계약서 문장과 맞지 않는 값이 있음(그 값은 쓰지 않음)",
                "Claude 판독을 받지 못함": "Claude가 읽은 결과를 받지 못함"}


def status_plain(s) -> str:
    if s not in STATUS_PLAIN:
        raise _Unknown(str(s))
    return STATUS_PLAIN[s]


@_rule(r"(?P<d>.+?): 조건 변경 (?P<n>\d+)건(?P<mfn>, MFN 조항 발견)?(?:, 참조 문서 Amendment No\.(?P<ref>\[[\d, ]*\]))?"
       r"(?: · Claude 대조 일치\((?P<bits>.+), (?P<r1>claude:\S+)\)| · Claude 대조: (?P<st>.+) → 판단 보류\((?P<r2>claude:\S+)\))?")
def _r_addendum(m):
    out = f"{_doc(m['d'])}: 바뀐 조건 {m['n']}건"
    if m["mfn"]:
        out += ", 다른 투자자의 더 좋은 조건을 고를 권리 조항이 있음"
    if m["ref"]:
        out += f", 언급한 다른 변경계약 번호 {m['ref']}"
    if m["bits"]:
        out += f" · 규칙과 {_reader(m['r1'])}가 각각 읽은 결과가 같습니다({'·'.join(_bit(b) for b in m['bits'].split('·'))})"
    elif m["st"]:
        out += f" · 규칙과 {_reader(m['r2'])}가 읽은 결과를 맞춰 보니 {status_plain(m['st'])} → 판단 보류"
    return out


@_rule(r"부속문서 판독: (?P<d>.+?)를 규칙과 Claude\((?P<r>claude:\S+)\)가 각각 읽어 같은 결과\(원문 대조 통과\) → 규칙 판독값으로 조건표 작성")
def _r_agree(m):
    return (f"부속문서 {_doc(m['d'])}를 규칙과 {_reader(m['r'])}가 각각 읽었고 결과가 같았습니다(계약서 문장과도 맞음). "
            "조건표에는 규칙이 읽은 값을 씁니다.")


@_rule(r"1단계\(인용 존재\)·2단계\(인용 속 값·대상 조항\) 통과: (?P<n>\d+)개 항목")
def _r_verify_ok(m):
    return f"뽑은 조건 {m['n']}개가 모두 계약서 문장에 그대로 있고, 그 문장 속 숫자와 조항도 맞습니다."


@_rule(r"(?P<n>\d+)개 항목 검증 실패 → 해당 항목만 다시 추출 \(시도 (?P<a>\d+)/(?P<b>\d+)\)")
def _r_verify_retry(m):
    return f"조건 {m['n']}개가 계약서 문장과 맞지 않아 그 조건만 다시 읽습니다(시도 {m['a']}/{m['b']})."


@_rule(r"(?P<a>\d+)회 시도 후에도 (?P<n>\d+)개 항목 근거 확보 실패: (?P<l>.+) → 사람 입력 필요로 표시")
def _r_verify_fail(m):
    return f"{m['a']}번 시도해도 조건 {m['n']}개는 계약서 문장 근거를 찾지 못했습니다: {m['l']} → 사람이 확인해 넣어야 하는 항목으로 표시했습니다."


# 원문 대조에서 받지 않은 이유(extract.verify_field · crosscheck.accept)
_REASONS = [
    (r"추출값 없음", lambda x: "읽은 값 없음"),
    (r"1단계 실패: 원문에 없는 인용\(가장 비슷한 조항과 유사도 (\S+)\)", lambda x: f"옮겨 적은 문장이 계약서에 없음(가장 비슷한 조항과 닮은 정도 {x[1]})"),
    (r"1단계 실패: 문서의 조항 구조를 읽지 못해 인용 위치를 확인할 수 없음", lambda x: "문서의 조항 구조를 읽지 못해 옮겨 적은 문장의 위치를 확인할 수 없음"),
    (r"1단계 실패: 인용이 한 조항 안에 있지 않아 위치를 확인할 수 없음", lambda x: "옮겨 적은 문장이 한 조항 안에 있지 않아 위치를 확인할 수 없음"),
    (r"1단계 실패: 인용은 원문에 있으나 기록된 조항 '(.*?)'이 아님\(실제 조항 (.*)\)",
     lambda x: f"옮겨 적은 문장은 계약서에 있지만 적어 낸 조항 '{x[1]}'이 아님(실제 조항 {x[2]})"),
    (r"1단계 실패: 기록된 페이지 (\S+)에 인용이 없음\(실제 (.*)쪽\)", lambda x: f"적어 낸 쪽 {x[1]}에 그 문장이 없음(실제 {x[2]}쪽)"),
    (r"2단계 실패: 추출값 '(.*)'이 숫자 형식이 아님\(형식 지시 위반\)", lambda x: f"읽은 값 '{x[1]}'이 숫자 형식이 아님"),
    (r"2단계 실패: 인용문 속 값 (.*?)에 추출값 (\S+)이 없음", lambda x: f"옮겨 적은 문장 속 숫자 {x[1]}에 읽은 값 {x[2]}이(가) 없음"),
    (r"2단계 실패: 한 문장에 요율 변경 표현이 여러 개라 적용 값을 판별할 수 없음", lambda x: "한 문장에 보수율을 바꾸는 표현이 여러 개라 어느 값을 적용할지 알 수 없음"),
    (r"2단계 실패: 변경 전 값 (\S+)을 선택함\(이 문장의 변경 후 값은 (\S+)\)", lambda x: f"바뀌기 전 값 {x[1]}을 골랐음(이 문장의 바뀐 뒤 값은 {x[2]})"),
    (r"2단계 실패: 기록한 이전 값 (\S+)이 인용문과 맞지 않음", lambda x: f"적어 낸 이전 값 {x[1]}이 옮겨 적은 문장과 맞지 않음"),
    (r"2단계 실패: 이 조건에 관한 문장이 아님\(단서어 (.*) 없음\)", lambda x: f"이 조건에 관한 문장이 아님(찾는 낱말 {x[1]} 없음)"),
    (r"2단계 실패: 다른 조건의 문장\('(.*)' 포함\)", lambda x: f"다른 조건에 관한 문장임('{x[1]}' 포함)"),
    (r"2단계 실패: 다른 대상\(‘(.*)’\) 조항을 인용", lambda x: f"다른 대상(‘{x[1]}’)에 관한 조항을 옮겨 적음"),
    (r"수신인 이름이 인용 안에 없음", lambda x: "받는 사람 이름이 옮겨 적은 문장 안에 없음"),
    (r"인용 속 날짜 (.*?)에 (\S+)이 없음", lambda x: f"옮겨 적은 문장 속 날짜 {x[1]}에 {x[2]}이(가) 없음"),
    (r"기록된 조항 '(.*)'에 인용이 없음", lambda x: f"적어 낸 조항 '{x[1]}'에 그 문장이 없음"),
    (r"인용 속 변경계약 번호 (.*?)에 (\S+)이 없음", lambda x: f"옮겨 적은 문장 속 변경계약 번호 {x[1]}에 {x[2]}이(가) 없음"),
]
_REASONS = [(re.compile(p), f) for p, f in _REASONS]


def reason_plain(r: str) -> str:
    """원문 대조 실패 이유 하나(또는 '; '로 이은 여러 개) → 쉬운 말."""
    out = []
    for one in str(r).split("; "):
        for pat, fn in _REASONS:
            x = pat.fullmatch(one)
            if x:
                out.append(fn(x))
                break
        else:
            raise _Unknown(one)
    return "; ".join(out)


@_rule(r"(?P<d>\S+) \[(?P<f>[^\]]+)\] 폐기: (?P<w>.+) → 판단 보류로 넘김")
def _r_drop_doc(m):
    return f"{_doc(m['d'])}의 [{m['f']}] 값은 계약서 문장과 맞지 않아 버렸습니다: {reason_plain(m['w'])} → 판단 보류로 넘깁니다."


@_rule(r"\[(?P<f>[^\]]+)\] 폐기: (?P<w>.+)")
def _r_drop(m):
    return f"[{m['f']}] 값은 계약서 문장과 맞지 않아 버렸습니다: {reason_plain(m['w'])}"


# ------------------------------------------------------------ 적용할 조건 정하기(메모·판단 보류)
@_rule(r"(?P<d>\S+) (?P<s>§\S+|Section \S+|¶\S+): (?P<f>.+?) → (?P<v>\S+) \((?P<t>[\d\-]+)부터\)")
def _r_change_note(m):
    return f"{_doc(m['d'])} {m['s']}: {m['t']}부터 {m['f']}을(를) {m['v']}(으)로 바꿉니다."


@_rule(r"(?P<d>\S+): 수신인이 이 투자자가 아님\('(?P<a>.+)': (?P<w>.+)\) → 적용하지 않음")
def _r_not_addressee(m):
    return f"{_doc(m['d'])}: 받는 사람이 검토 대상 투자자가 아니라서('{m['a']}': {m['w']}) 적용하지 않습니다."


@_rule(r"적용 조건 결정: LPA (?P<s>§\S+|§Section \S+|Section \S+)의 (?P<f>.+?) (?P<v>\S+)는 인용이 원문과 일치하지만, "
       r"이 투자자에게는 사이드레터 (?P<s2>§\S+)의 (?P<v2>\S+)가 우선 적용")
def _r_side_wins(m):
    return (f"적용할 조건: 본계약 {m['s']}의 {m['f']} {m['v']}도 계약서 문장과 맞지만, 이 투자자에게는 사이드레터 {m['s2']}의 "
            f"{m['v2']}를 먼저 적용합니다.")


@_rule(r"(?P<d>\S+): 키맨 사건으로 투자기간 종료일 (?P<a>\S+) → (?P<b>\S+)")
def _r_keyman(m):
    return f"{_doc(m['d'])}: 핵심 운용 인력(키맨) 사건으로 투자기간 종료일이 {m['a']}에서 {m['b']}(으)로 바뀌었습니다."


_CLAUSE = {"키맨 조항": "핵심 인력(키맨) 조항", "설립비용 한도": "설립비용 한도", "클로백(성과보수 반환)": "성과보수 돌려주기 조항(클로백)",
           "후속 펀드 보수 조항": "다음 펀드 보수 조항"}
_CLAUSE_REST = {"계산에 반영": "계산에 반영합니다", "통지 문서 반영": "통지 문서 내용을 반영합니다",
                "사건 통지 없음 → 원래 투자기간 적용": "사건 통지가 없어 원래 투자기간을 적용합니다",
                "최종 분배 때만 적용 — 이번 검토 기간은 중간 분배라 해당 없음(미지원 기능)":
                    "마지막 분배 때만 적용하는 조항입니다 — 이번 검토 기간은 중간 분배라 해당하지 않습니다(이 프로그램이 지원하지 않는 기능)",
                "다른 펀드 대상 → 이 펀드 계산에서 제외": "다른 펀드에 대한 조항이라 이 펀드 계산에서 뺍니다"}


@_rule(r"(?P<c>키맨 조항|설립비용 한도|클로백\(성과보수 반환\)|후속 펀드 보수 조항)\((?P<s>§[^)]*|Section [^)]*)\): (?P<r>.+)")
def _r_clause(m):
    if m["r"] not in _CLAUSE_REST:
        raise _Unknown(m[0])
    return f"{_CLAUSE[m['c']]}({m['s']}): {_CLAUSE_REST[m['r']]}."


@_rule(r"검토 기간 분배 (?P<n>\d+)건\((?P<d>.+)\): 보고서 간 분배 이력·납입 내역 일치 확인 → 날짜순 누적 워터폴로 각각 검사")
def _r_dists_note(m):
    return (f"검토 기간의 분배 {m['n']}건({m['d']}): 보고서끼리 분배 기록과 납입 기록이 맞는 것을 확인했고, "
            "날짜 순서대로 쌓아 가며 하나씩 검사합니다.")


@_rule(r"조건표 타임라인 작성: (?P<n>\d+)개 조건, 판단 보류 (?P<k>\d+)건")
def _r_timeline(m):
    return f"조건표를 만들었습니다: 조건 {m['n']}개, 판단 보류 {m['k']}건."


@_rule(r"LPA에서 '(?P<f>.+?)'를 검증된 근거와 함께 찾지 못함 → 사람 입력 필요")
def _r_missing(m):
    return f"본계약에서 '{m['f']}'을(를) 계약서 문장 근거와 함께 찾지 못했습니다 → 사람이 확인해 넣어야 합니다."


@_rule(r"(?P<d>\S+)가 참조하는 Amendment No\. (?P<n>\d+)가 제공되지 않음 → 그 문서의 조건 변경을 알 수 없어 계산 보류")
def _r_ref_missing(m):
    return f"{_doc(m['d'])}가 언급하는 변경계약 {m['n']}호가 없습니다 → 그 문서가 바꾼 조건을 알 수 없어 계산하지 않고 멈췄습니다."


@_rule(r"변경계약 번호가 연속되지 않음: (?P<n>\[.*?\]) → 빠진 변경계약의 조건 변경을 알 수 없어 계산 보류")
def _r_gap(m):
    return f"변경계약 번호가 이어지지 않습니다({m['n']}) → 빠진 변경계약이 바꾼 조건을 알 수 없어 계산하지 않고 멈췄습니다."


@_rule(r"사이드레터에 MFN\(다른 투자자의 더 유리한 조건을 선택할 권리\) 조항이 있으나, 선택권 행사 여부와 다른 투자자 조건이 문서에 없음 → 최종 요율 확정 불가")
def _r_mfn(m):
    return ("사이드레터에 '다른 투자자의 더 유리한 조건을 고를 수 있는 권리' 조항이 있지만, 그 권리를 썼는지와 다른 투자자의 조건이 "
            "문서에 없습니다 → 최종 보수율을 정할 수 없습니다.")


@_rule(r"(?P<f>[^:]+?) (?P<v>\S+)가 정상 범위\((?P<r>\S+)\) 밖")
def _r_range(m):
    return f"{m['f']} {m['v']}이(가) 정상 범위({m['r']}) 밖입니다."


@_rule(r"캐치업 비율\((?P<a>\S+)\)이 성과보수율\((?P<b>\S+)\) 이하 — 워터폴 산식상 성립 불가")
def _r_catchup(m):
    return f"캐치업 비율({m['a']})이 성과보수율({m['b']}) 이하라 성과보수 계산식이 성립하지 않습니다."


@_rule(r"연 일수 (?P<d>\S+)는 지원하지 않음\(360·365만 지원\)")
def _r_daycount(m):
    return f"1년 일수 {m['d']}는 지원하지 않습니다(360·365만 지원)."


# 규칙 판독 ↔ Claude 판독 대조 판단 보류(crosscheck.issue_message): ' / '로 이은 여러 부분
LABEL_PLAIN = {"요율": "보수율", "기간 구분(투자기간 중·후)": "기간 구분(투자기간 중·뒤)", "규칙만 읽음": "규칙만 읽은 값",
               "Claude만 읽음": "Claude만 읽은 값", "못 읽은 문장": "못 읽은 문장", "시행일": "효력 시작일",
               "참조하는 변경계약 번호": "언급한 변경계약 번호", "수신인": "받는 사람", "MFN 조항": "더 좋은 조건을 고를 권리 조항",
               "투자기간 종료일": "투자기간 종료일", "문서 안 지시문": "문서 안에 있는 지시하는 문장", "changes": "보수율"}


def label_plain(x) -> str:
    if x not in LABEL_PLAIN:
        raise _Unknown(str(x))
    return LABEL_PLAIN[x]


def _side_value(v: str, who: str) -> str:
    v = v.strip()
    ga, eun = ("규칙이", "규칙은") if who == "규칙" else (f"{who}가", f"{who}는")
    if v == "받지 않음(원문 대조 실패)":
        return f"{ga} 읽은 값은 계약서 문장과 맞지 않아 쓰지 않음"
    if v == "읽지 않음(또는 받지 않음)":
        return f"{who} 값은 없거나 쓰지 않음"
    if v == "읽지 않음":
        return f"{eun} 읽지 않음"
    if v == "읽음 또는 해당 없음":
        return f"{eun} 읽었거나 해당 없음"
    x = re.fullmatch(r"못 읽음\((.*)\)", v)
    if x:
        return f"{eun} 읽지 못함({x[1]})"
    return f"{ga} 읽은 값 {v}"


_CC_PARTS = [
    # 'Claude 호출 실패…'·'Claude 답 형식 오류…'는 아래 일반 'Claude 값' 틀보다 먼저 본다
    (r"Claude 호출 실패\(ClaudeFailed: (?P<e>.+)\)", lambda x: f"Claude 호출 실패({_conv(x['e'])})"),
    (r"Claude 답 형식 오류: (?P<e>.+)", lambda x: f"Claude의 답이 정해진 형식이 아님({x['e']})"),
    (r"(?P<l>[^:]+): 규칙 (?P<v>.+)",lambda x: f"{label_plain(x['l'])}: {_side_value(x['v'], '규칙')}"),
    (r"Claude (?P<v>.+?)(?: — 원문 (?P<q>\".*\")(?: \((?P<s>[^()]+)\))?)?",
     lambda x: _side_value(x["v"], "Claude") + (f" — 계약서 원문 {x['q']}" if x["q"] else "") + (f" ({x['s']})" if x["s"] else "")),
    (r"받지 않음: Claude (?P<i>changes|수신인|시행일|참조하는 변경계약 번호|MFN 조항|투자기간 종료일|못 읽은 문장|\S+) ?(?P<v>.*?) — (?P<w>.+?)"
     r"(?: — Claude 인용 (?P<q>\".*\"))?",
     lambda x: f"쓰지 않은 값: Claude가 읽은 {label_plain(x['i'])} {x['v']} — {reason_plain(x['w'])}"
               + (f" — Claude가 옮겨 적은 문장 {x['q']}" if x["q"] else "")),
    (r"제안값\(확정 아님, 자동 입력 안 함\): (?P<v>.+?) — Claude 판독, 원문 대조 통과 — 원문 (?P<q>\".*\") \((?P<d>.+?) (?P<s>§\S+|¶\S+|Section \S+), (?P<p>\d+)쪽\)",
     lambda x: f"참고용 값(확정 아님, 자동으로 넣지 않음): {x['v']} — Claude가 읽었고 계약서 문장과 맞음 — 원문 {x['q']} ({_doc(x['d'])} {x['s']}, {x['p']}쪽)"),
    (r"→ 대조할 수 없어 계산 보류: 다시 실행하거나 규칙 판독\(offline\)으로 실행\(메모·값 입력으로는 진행 불가\)",
     lambda x: "→ 맞춰 볼 수 없어 계산하지 않고 멈췄습니다: 다시 실행하거나 규칙 판독으로 실행하세요(메모나 값 입력으로는 진행할 수 없음)"),
    (r"→ 원문을 확인하고 (?P<f>.+?)을\(를\) 근거와 함께 직접 입력해야 계산\(메모만으로는 진행 불가\)",
     lambda x: f"→ 계약서 원문을 확인하고 {x['f']} 값을 근거와 함께 직접 넣어야 계산합니다(메모만으로는 진행할 수 없음)"),
]
_CC_PARTS = [(re.compile(p, re.S), f) for p, f in _CC_PARTS]


def _cc_part(p: str) -> str:
    for pat, fn in _CC_PARTS:
        x = pat.fullmatch(p)
        if x:
            return fn(x)
    raise _Unknown(p)


@_rule(r"(?P<d>[^:]+?):? 규칙 판독과 Claude 판독 대조 — (?P<rest>.+)")      # 문서 이름에는 ':'가 없다(앞에 붙은 '판단 보류:' 등과 섞이지 않게)
def _r_cc_issue(m):
    parts = m["rest"].split(" / ")
    head = f"{_doc(m['d'])}: 규칙과 Claude가 각각 읽은 결과를 맞춰 보니 {status_plain(parts[0])}"
    return " / ".join([head] + [_cc_part(p) for p in parts[1:]])


@_rule(r"(?P<p>판단 보류|경고): (?P<r>.+)")
def _r_prefixed(m):
    return f"{m['p']}: {_conv(m['r'])}"


@_rule(r"적용하지 않은 문서: (?P<d>.+?) — (?P<r>.+)")
def _r_excluded_line(m):
    return f"적용하지 않은 문서: {_doc(m['d'])} — {_conv(m['r'])}"


@_rule(r"이전 입력 오류\(엔진이 받지 않음\): (?P<r>.+)")
def _r_prev_err(m):
    return f"지난번 입력에서 받지 않은 것: {_conv(m['r'])}"


# ------------------------------------------------------------ 판단 근거(explain.basis) · 검토 범위
@_rule(r"수신인 '(?P<a>.+?)' — 검토 대상 '(?P<b>.+?)'와 (?P<w>.+)")
def _r_excl_reason(m):
    return f"받는 사람 '{m['a']}' — 검토 대상 '{m['b']}'와 {m['w']}"


@_rule(r"적용하지 않음: (?P<d>.+?) — (?P<r>.+)")
def _r_basis_excl(m):
    return f"적용하지 않은 문서: {_doc(m['d'])} — {_conv(m['r'])}"


@_rule(r"적용함: (?P<d>\S+) (?P<s>§\S+|Section \S+|¶\S+) (?P<f>.+?) (?P<v>\S+)")
def _r_basis_applied(m):
    return f"적용한 문서: {_doc(m['d'])} {m['s']} {m['f']} {m['v']}"


@_rule(r"의뢰 범위의 예상 분기 (?P<a>.+?) / 받은 분기 (?P<b>.+?) / 없는 분기 (?P<c>.+)")
def _r_basis_intake(m):
    return f"검토 범위에 있어야 할 분기 {m['a']} / 받은 분기 {m['b']} / 빠진 분기 {m['c']}"


@_rule(r"계약 문서에서 읽은 조건표\(아래 근거 원문 참고\)")
def _r_basis_default(m):
    return "계약 문서에서 읽은 조건표(아래 계약서 원문 참고)"


@_rule(r"읽기 방식: (?P<r>Claude\([^)]*\))로 읽기 — 계약 문서를 보냈으나 판독을 받지 못함\(호출 (?P<n>\d+)회\)")
def _r_basis_hold(m):
    return f"읽기 방식: {m['r']}로 읽기 — 계약 문서를 보냈지만 읽은 결과를 받지 못했습니다(호출 {m['n']}회)."


@_rule(r"의뢰 범위 (?P<a>[\d\-]+)~(?P<b>[\d\-]+) \((?P<q>[^)]*)\) · 실제 검사 분기 (?P<c>.+)")
def _r_scope_label(m):
    return f"검토 범위 {m['a']}~{m['b']} ({m['q']}) · 실제로 검사한 분기 {m['c']}"


# ------------------------------------------------------------ 사람 확인(승인) · 이전 승인 기록
@_rule(r"승인자 (?P<a>.+?) 승인(?:, 수정 (?P<n>\d+)건\((?P<e>.*)\))?(?:, 판단 보류 (?P<k>\d+)건 해소)? → 계산 완료 후 장기 메모리에 저장")
def _r_approved(m):
    out = f"승인자 '{m['a']}'가 조건표를 승인했습니다"
    if m["n"]:
        out += f"(값 수정 {m['n']}건: {m['e']})"
    if m["k"]:
        out += f"(판단 보류 {m['k']}건 해결)"
    return out + ". 계산이 끝나면 승인 기록을 저장합니다."


@_rule(r"보류\((?P<a>.*?)\): 확인 필요 (?P<n>\d+)개 항목 → 운용사 자료 요청서 작성, 계산하지 않고 종료 \(승인 기록 저장 안 함\)")
def _r_hold_ev(m):
    return f"보류('{m['a']}'): 확인할 항목 {m['n']}개 → 운용사 자료 요청서를 만들고, 계산하지 않고 끝냈습니다(승인 기록은 저장하지 않음)."


@_rule(r"조건표 반려\((?P<a>.*?)\): (?P<c>.*) → 종료")
def _r_reject_ev(m):
    return f"'{m['a']}'가 조건표를 반려했습니다: {m['c']} → 끝냈습니다."


@_rule(r"승인자 (?P<a>.+?) 보류: 운용사 자료 확인 후 재실행 \((?P<n>\d+)개 항목\)")
def _r_hold_stop(m):
    return f"승인자 '{m['a']}'가 보류했습니다: 운용사 자료를 확인한 뒤 다시 실행합니다({m['n']}개 항목)."


@_rule(r"승인자 (?P<a>.+?) 반려: (?P<c>.*)")
def _r_reject_stop(m):
    return f"승인자 '{m['a']}'가 반려했습니다: {m['c']}"


@_rule(r"승인 입력 검증 실패 → 다시 승인 요청: (?P<e>.+)")
def _r_apply_fail(m):
    return "승인 입력에 문제가 있어 다시 승인을 요청합니다: " + " / ".join(_conv(e) for e in m["e"].split("; "))


@_rule(r"판단 보류 사항 미해소: (?P<w>.+?) \(issue_id=[^)]*\)")
def _r_err_unresolved(m):
    return f"아직 풀리지 않은 판단 보류: {_conv(m['w'])}"


@_rule(r"메모로 해소할 수 없는 판단 보류: (?P<w>.+) → 보류\(자료 요청\) 또는 반려 후 자료를 보완해 다시 실행(?: 또는 (?P<f>.+?) 값을 근거와 함께 직접 입력)?")
def _r_err_unresolvable(m):
    out = (f"메모만으로는 풀 수 없는 판단 보류: {_conv(m['w'])} → '보류'(자료 요청)나 '반려'를 고른 뒤 자료를 보완해 다시 실행하세요")
    if m["f"]:
        out += f". 또는 {m['f']} 값을 근거와 함께 직접 넣으세요"
    return out + "."


@_rule(r"MFN 판단 미해소: 행사 여부\(yes/no\)가 필요함 \(issue_id=[^)]*\)")
def _r_err_mfn(m):
    return "'다른 투자자의 더 좋은 조건을 고를 권리'를 썼는지(행사함/행사 안 함)를 아직 고르지 않았습니다."


@_rule(r"MFN 행사: 다른 투자자 조건으로 바뀐 관리보수율을 수정값\(근거 포함\)으로 입력해야 함")
def _r_err_mfn_yes(m):
    return "'더 좋은 조건을 고를 권리'를 썼다면, 다른 투자자 조건으로 바뀐 관리보수율을 고친 값(근거 포함)으로 넣어야 합니다."


@_rule(r"조건표에 값이 없는 항목: (?P<l>.+)")
def _r_err_empty(m):
    return f"조건표에 값이 비어 있는 항목: {m['l']}"


@_rule(r"(?P<f>[^:]+?) 값 형식 오류: (?P<v>.*)")
def _r_err_format(m):
    return f"{m['f']}에 넣은 값 '{m['v']}'의 형식이 올바르지 않습니다."


@_rule(r"(?P<f>[^:]+?) 값 범위 오류: (?P<v>.*)")
def _r_err_range(m):
    return f"{m['f']}에 넣은 값 {m['v']}이(가) 받을 수 있는 범위 밖입니다."


@_rule(r"(?P<f>[^:]+?) 허용되지 않는 값: (?P<v>.*) \(가능: (?P<ok>.*)\)")
def _r_err_allowed(m):
    return f"{m['f']}에는 '{m['v']}'을(를) 넣을 수 없습니다(넣을 수 있는 값: {m['ok']})."


@_rule(r"(?P<f>[^:]+?) 수정 사유\(근거\)가 필요함")
def _r_err_reason(m):
    return f"{m['f']}을(를) 고친 이유(근거)를 적어야 합니다."


@_rule(r"(?P<f>[^:]+?): 계산에 쓰이는 날 중 값이 없는 날 (?P<d>.+) → 그날에 적용되는 값을 입력해야 함")
def _r_err_uncovered(m):
    return f"{m['f']}: 계산에 쓰이는 날 중 값이 없는 날이 있습니다({m['d']}) → 그날에 적용되는 값을 넣어야 합니다."


@_rule(r"승인자 이름이 필요함")
def _r_err_name(m):
    return "승인자 이름이 필요합니다."


@_rule(r"(?P<f>[^:]+?): 원문 근거\((?P<d>\S+) (?P<s>\S+) (?P<q>\".*\")\)의 값 (?P<v>\S+)와 다른 (?P<n>\S+)로 수정하려 함 → 의도한 변경이면 확인 필요")
def _r_err_override(m):
    return (f"{m['f']}: 계약서 근거({_doc(m['d'])} {m['s']} {m['q']})의 값 {m['v']}와 다른 {m['n']}(으)로 고치려고 합니다 → "
            "일부러 바꾸는 것이면 '원문 근거의 값과 다르게 바꾸는 것을 확인함'에 표시해 주세요.")


@_rule(r"수정 후 조건 제약 위반\((?P<d>[\d\-]+) 기준\): (?P<w>.+)")
def _r_err_constraint(m):
    return f"값을 고친 뒤 조건끼리 맞지 않습니다({m['d']} 기준): {_conv(m['w'])}"


@_rule(r"같은 조건의 승인 v(?P<v>\d+)이 있으나, 이 실행은 승인 대기 중 입력 변경으로 다시 시작한 차수 (?P<r>\d+) → 자동 재사용하지 않고 다시 승인 받음")
def _r_mem1(m):
    return (f"같은 조건으로 받은 승인 v{m['v']}이 있지만, 이번은 승인을 기다리는 동안 자료가 바뀌어 다시 시작한 {m['r']}번째 검사라 "
            "그 승인을 자동으로 쓰지 않고 다시 승인을 받습니다.")


@_rule(r"같은 조건의 승인 v(?P<v>\d+)이 있으나 이번 실행에 판단 보류 (?P<n>\d+)건 → 재사용하지 않고 다시 승인 받음")
def _r_mem2(m):
    return f"같은 조건으로 받은 승인 v{m['v']}이 있지만 이번 실행에 판단 보류가 {m['n']}건 있어, 그 승인을 쓰지 않고 다시 승인을 받습니다."


@_rule(r"기존 승인 v(?P<v>\d+)은 평가 모드\(스크립트\) 승인 → 사람 실행에는 재사용하지 않고 사람 승인 받음")
def _r_mem3(m):
    return f"기존 승인 v{m['v']}은 시험용 스크립트가 한 승인이라, 사람이 하는 실행에는 쓰지 않고 사람의 승인을 받습니다."


@_rule(r"승인 v(?P<v>\d+)의 조건표를 이번 실행 조건표로 다시 만들 수 없음 → 재사용하지 않고 다시 승인 받음")
def _r_mem4(m):
    return f"승인 v{m['v']}의 조건표를 이번 실행의 조건표로 다시 만들 수 없어, 그 승인을 쓰지 않고 다시 승인을 받습니다."


@_rule(r"투자자·계약 문서\(지문 [0-9a-f]+…\)·조건표\(지문 [0-9a-f]+…\)·계산 규칙 (?P<rv>\S+)이 모두 같은 승인 v(?P<v>\d+)"
       r"\(승인자 (?P<a>.+), (?P<t>[^,()]+)\) → 재승인 생략\. 계산은 이번 실행이 정한 조건표로 함(?:\(사람 수정 (?P<n>\d+)건 재적용\))?")
def _r_mem_reuse(m):
    out = (f"투자자·계약 문서·조건표·계산 규칙({m['rv']})이 모두 이전 승인 v{m['v']}(승인자 {m['a']}, {m['t']})와 같아 다시 승인받지 않습니다. "
           "계산은 이번 실행이 정한 조건표로 합니다")
    if m["n"]:
        out += f"(사람이 고친 값 {m['n']}건 다시 적용)"
    return out + "."


_PREV_WHY = {"계약 문서 묶음이 바뀜": "계약 문서 묶음이 바뀌었습니다", "문서에서 읽은 조건이 승인 당시와 다름": "문서에서 읽은 조건이 승인 때와 다릅니다",
             "계산 규칙이 바뀜": "계산 규칙이 바뀌었습니다", "재사용 조건 불일치": "다시 쓸 수 있는 조건이 맞지 않습니다"}


@_rule(r"이 투자자의 이전 승인 v(?P<v>\d+): (?P<w>.+?) → 그대로 쓰지 않고 새로 승인 받음(?:\(이전 사람 수정 (?P<n>\d+)건은 승인 요청서에 참고로 표시\))?")
def _r_mem_prev(m):
    if m["w"] not in _PREV_WHY:
        raise _Unknown(m[0])
    out = f"이 투자자의 이전 승인 v{m['v']}: {_PREV_WHY[m['w']]} → 그대로 쓰지 않고 새로 승인을 받습니다"
    if m["n"]:
        out += f"(이전에 사람이 고친 값 {m['n']}건은 승인 화면에 참고로 보여 줌)"
    return out + "."


@_rule(r"승인 대기 중 입력 변경 감지\((?P<x>.+?)\) → 옛 조건표 승인 거부, 이 실행의 추출·조건표·승인 요청을 모두 무효화하고 새 차수 실행 시작")
def _r_superseded_ev(m):
    return (f"승인을 기다리는 동안 자료가 바뀌었습니다({m['x']}) → 예전 조건표는 승인하지 않고, 이번 실행에서 읽은 값·조건표·승인 요청을 "
            "모두 무효로 한 뒤 새로 검사합니다.")


@_rule(r"승인 대기 중 입력 변경\((?P<x>.+?)\) → 이 승인 요청\(실행 (?P<id>\S+)\) 무효, 새 차수 실행으로 다시 수집·판단")
def _r_superseded_stop(m):
    return f"승인을 기다리는 동안 자료가 바뀌었습니다({m['x']}) → 이 승인 요청(실행 {m['id']})은 무효이고, 새로 자료를 읽고 판단합니다."


@_rule(r"승인 거부: (?P<r>.+)")
def _r_refused(m):
    return f"승인을 받지 않았습니다: {m['r']}"


# ------------------------------------------------------------ 계산 · 청구액과 비교 · 원인 찾기
_ROW = {"총 관리보수": "보수 총액", "상계 적용액": "보수에서 빼 준 수수료", "순 관리보수": "실제 청구한 관리보수", "상계 이월 잔액(분기 말)": "다음 분기로 넘길 공제액"}


@_rule(r"(?P<q>\d{4}Q\d) 재계산: 총 (?P<a>\S+) / 상계 (?P<b>\S+) / 순 (?P<c>\S+) / 분기 말 이월 (?P<d>\S+) \(투자기간 (?P<x>\d+)일·이후 (?P<y>\d+)일\)")
def _r_calc(m):
    return (f"{m['q']} 다시 계산: 보수 총액 {m['a']} / 보수에서 빼 준 수수료 {m['b']} / 실제 청구할 관리보수 {m['c']} / "
            f"다음 분기로 넘길 공제액 {m['d']} (투자기간 {m['x']}일·투자기간 뒤 {m['y']}일)")


@_rule(r"(?P<q>\S+) 재계산 실패\((?P<e>\w+)\) → 이 분기는 검사하지 못함")
def _r_calc_fail(m):
    return f"{m['q']} 다시 계산하다 오류가 나서({m['e']}) 이 분기는 검사하지 못했습니다."


_INTEG = [(r"기초 이월 잔액\((\S+)\)이 전 분기 말 잔액\((\S+)\)과 다름", "분기 초에 넘겨받은 공제액({0})이 지난 분기 말에 남은 공제액({1})과 다릅니다"),
          (r"포트폴리오 수수료 상계 크레딧 보고액\((\S+)\)이 재계산\((\S+)\)과 다름",
           "보고서에 적힌 '투자한 회사에서 받은 수수료 공제액'({0})이 다시 계산한 금액({1})과 다릅니다"),
          (r"설립비용 초과분 크레딧 보고액\((\S+)\)이 재계산\((\S+)\)과 다름", "보고서에 적힌 '설립비용 한도 초과분 공제액'({0})이 다시 계산한 금액({1})과 다릅니다")]
for _p, _t in _INTEG:
    _rule(_p)(lambda m, _t=_t: _t.format(*m.groups()))


@_rule(r"(?P<q>\S+) 보고서 자체 점검: (?P<i>.+)")
def _r_integ_ev(m):
    return f"{m['q']} 보고서 안의 숫자끼리 점검: {_conv(m['i'])}"


@_rule(r"(?P<q>\S+) 청구 (?P<n>\d+)개 항목 모두 허용오차 이내")
def _r_match(m):
    return f"{m['q']} 청구한 {m['n']}개 항목이 모두 계약서대로 계산한 금액과 같습니다(허용 오차 안)."


_DIFF_ITEM = re.compile(r"(?P<l>.+?) (?P<n>[+\-][\d,]+\.\d+)")


@_rule(r"(?P<q>\d{4}Q\d) 차이 발견: (?P<d>.+)")
def _r_diff(m):
    items = []
    for part in m["d"].split(", "):
        x = _DIFF_ITEM.fullmatch(part)
        if not x or x["l"] not in _ROW:
            raise _Unknown(m[0])
        items.append(f"{_ROW[x['l']]} {x['n']}")
    return f"{m['q']} 차이를 찾았습니다(청구액 − 계산액): " + ", ".join(items)


def _cause(c: str) -> str:
    parts = [p.strip() for p in str(c).split(" + ") if p.strip()]
    if not parts or any(p not in CAUSE_PLAIN for p in parts):
        raise _Unknown(c)
    return cause_plain(c)


@_rule(r"(?P<q>\S+) 원인 후보\(재현됨\): (?P<c>.+) — 가설 (?P<n>\d+)개 조합 시험")
def _r_cause1(m):
    return (f"{m['q']} 원인 후보: {_cause(m['c'])} — 이렇게 계산하면 운용사 청구액이 그대로 나옵니다. "
            f"실수 유형 조합 {m['n']}개를 시험했습니다.")


@_rule(r"(?P<q>\S+) 원인 확정 불가: 서로 다른 설명 (?P<n>\d+)개가 같은 금액을 재현 → 후보 모두 질의 \((?P<c>.+)\)")
def _r_cause_amb(m):
    return (f"{m['q']} 원인을 하나로 정할 수 없습니다: 서로 다른 설명 {m['n']}개가 똑같이 청구액을 만들어 냅니다 → 후보를 모두 운용사에 묻습니다"
            f"({' / 또는 '.join(_cause(c) for c in m['c'].split(' / '))})")


@_rule(r"(?P<q>\S+) 가설 (?P<n>\d+)개 조합으로 재현 실패 → 원인 미상, 사람 검토")
def _r_cause_none(m):
    return f"{m['q']} 실수 유형 조합 {m['n']}개로도 청구액이 나오지 않습니다 → 원인을 알 수 없어 사람이 검토해야 합니다."


@_rule(r"(?P<d>\S+) 성과보수 청구 (?P<a>\S+) = 누적 워터폴 재계산과 일치")
def _r_carry_ok(m):
    return f"{m['d']} 성과보수 청구 {m['a']}은(는) 계약서의 분배 순서대로 처음부터 쌓아 다시 계산한 금액과 같습니다."


def _carry_why(w: str) -> str:
    if w == "원인 미상 → 사람 검토":
        return "원인을 알 수 없어 사람이 검토해야 함"
    x = re.fullmatch(r"원인 후보: (.+)", w)
    if x:
        return f"원인 후보: {_cause(x[1])}"
    x = re.fullmatch(r"원인 확정 불가\(후보: (.+)\)", w)
    if x:
        return "원인을 하나로 정할 수 없음(후보: " + " / 또는 ".join(_cause(c) for c in x[1].split(" / ")) + ")"
    raise _Unknown(w)


@_rule(r"(?P<d>\S+) 성과보수 차이 (?P<x>[+\-]\S+) \(청구 (?P<a>\S+) vs 재계산 (?P<b>\S+)\) → (?P<w>.+)")
def _r_carry_diff(m):
    return f"{m['d']} 성과보수 차이 {m['x']}(청구 {m['a']}, 다시 계산 {m['b']}) → {_carry_why(m['w'])}"


@_rule(r"(?P<d>\S+) 분배의 과거 분배 이력 불일치: 실제 GP 지급 누계가 모델보다 (?P<x>[+\-]\S+) → 별도 확인 항목")
def _r_hist_flag(m):
    return (f"{m['d']} 분배: 과거 분배 기록이 계산과 다릅니다. 지금까지 운용사가 실제로 받은 성과보수 합계가 계산보다 {m['x']} "
            "→ 따로 확인할 항목입니다.")


@_rule(r"(?P<d>\S+) 성과보수 재계산 실패\((?P<e>\w+)\) → 이 분배는 검사하지 못함")
def _r_carry_fail(m):
    return f"{m['d']} 성과보수를 다시 계산하다 오류가 나서({m['e']}) 이 분배는 검사하지 못했습니다."


@_rule(r"검토 기간 분배 (?P<n>\d+)건을 날짜순 누적 워터폴로 모두 검사: (?P<d>.+)")
def _r_dists(m):
    return f"검토 기간의 분배 {m['n']}건을 날짜 순서대로 쌓아 가며 모두 검사했습니다: {m['d']}"


@_rule(r"과거 분배 이력\(중복 제거\) 건별 차이: (?P<x>.+?) / 순합 (?P<y>[+\-]\S+)\(개별 차이가 있으면 순합과 무관하게 확인 대상\)")
def _r_hist_items(m):
    return f"과거 분배 기록(겹치는 것 뺌) 건별 차이: {m['x']} / 모두 더한 값 {m['y']}(한 건이라도 차이가 있으면 합과 관계없이 확인할 항목)"


@_rule(r"과거 분배 이력 장부 불일치 → 판정하지 못함: (?P<r>.+)")
def _r_hist_conflict(m):
    return f"과거 분배 기록끼리 맞지 않아 판정하지 못했습니다: {m['r']}"


@_rule(r"기간 영향: 순 관리보수 청구 차이 누계 (?P<a>[+\-]\S+), 종료 시점 상계 이월 부족분 (?P<b>[+\-]\S+)\(미실현\) — 발생액과 잔액을 따로 집계")
def _r_ledger(m):
    return (f"기간 전체 영향: 실제 청구한 관리보수의 차이 합계 {m['a']}, 기간 끝에 남아 있어야 할 공제액의 부족분 {m['b']}"
            "(아직 돈이 나가지 않은 금액) — 이미 생긴 차이와 남은 공제액을 따로 셉니다.")


@_rule(r"기간 장부 계산 실패\((?P<e>\w+)\) → 기간 영향을 집계하지 못함")
def _r_ledger_fail(m):
    return f"기간 전체 계산 중 오류가 나서({m['e']}) 기간 전체 영향을 합계 내지 못했습니다."


# ------------------------------------------------------------ 보고서 작성
@_rule(r"내부 검토 메모 \+ 운용사 질의서 초안 작성 \(확인 필요 (?P<n>\d+)건\) → 발행 절차\(저장 확인 → 승인 기록 → 최신본 공개\)로")
def _r_report(m):
    return (f"내부 검토 메모와 운용사 질의서 초안을 만들었습니다(확인 필요 {m['n']}건). 다음은 결과 저장 절차입니다"
            "(저장 확인 → 승인 기록 → 최신 결과로 표시).")


@_rule(r"검사하지 못한 항목 (?P<n>\d+)개 → 완료로 처리하지 않음\(질의서 미작성, 승인 기록 미저장\): (?P<r>.+)")
def _r_gaps_ev(m):
    return f"검사하지 못한 항목이 {m['n']}개라 완료로 하지 않았습니다(질의서를 만들지 않았고 승인 기록도 저장하지 않음): {m['r']}"


@_rule(r"검사하지 못한 항목: (?P<r>.+)")
def _r_gaps_stop(m):
    return f"검사하지 못한 항목: {m['r']}"


@_rule(r"보고서 작성 실패\((?P<e>\w+)\) → 완료로 처리하지 않음, 승인 기록 저장 안 함")
def _r_report_fail(m):
    return f"보고서를 만들다 오류가 나서({m['e']}) 완료로 하지 않았고, 승인 기록도 저장하지 않았습니다."


@_rule(r"보고서 표시 내용이 계산 결과와 1:1로 맞지 않음 → 완료로 처리하지 않음: (?P<r>.+)")
def _r_report_gap(m):
    return f"보고서에 적힌 내용이 계산 결과와 하나하나 맞지 않아 완료로 하지 않았습니다: {m['r']}"


# ------------------------------------------------------------ Claude로 읽기: 진행 알림 · 판독 보류 사유 · 대조 줄
@_rule(r"계약서\(LPA\)를 Claude가 읽는 중\(호출 (?P<a>\d+)/(?P<b>\d+)\)(?P<r> — 일시 오류로 다시 보냄)?")
def _r_prog_lpa(m):
    return f"본계약을 Claude가 읽는 중(호출 {m['a']}/{m['b']})" + (" — 잠깐 생긴 오류라 다시 보냄" if m["r"] else "")


@_rule(r"부속문서 (?P<d>.+?):? 규칙과 Claude가 각각 읽는 중\(호출 (?P<a>\d+)/(?P<b>\d+)\)(?P<r> — 일시 오류로 다시 보냄)?")
def _r_prog_add(m):
    return f"부속문서 {_doc(m['d'])}를 규칙과 Claude가 각각 읽는 중(호출 {m['a']}/{m['b']})" + (" — 잠깐 생긴 오류라 다시 보냄" if m["r"] else "")


@_rule(r"Claude 답 받음 → 코드가 원문 대조\(인용·값·조항\) 중")
def _r_prog_check(m):
    return "Claude의 답을 받았습니다 → 프로그램이 계약서 문장·숫자·조항과 맞는지 확인하는 중"


@_rule(r"Claude 답 받음 → 코드가 원문 대조 후 규칙 판독과 비교 중")
def _r_prog_check2(m):
    return "Claude의 답을 받았습니다 → 프로그램이 계약서 문장과 맞는지 확인한 뒤 규칙이 읽은 결과와 비교하는 중"


@_rule(r"끝 — 결과를 화면에 그립니다\(계산은 승인 뒤 Python이 합니다\)")
def _r_prog_end(m):
    return "끝났습니다 — 결과를 화면에 보여 줍니다(계산은 승인 뒤 프로그램이 합니다)"


@_rule(r"Claude 답 형식 오류: 정해진 도구\(record_fee_terms\)로 답하지 않음")
def _r_hold_format(m):
    return "Claude의 답이 정해진 형식이 아닙니다(정해진 방식으로 답하지 않음)"


@_rule(r"실행 1번당 Claude 호출 상한\((?P<n>\d+)회\)에 도달해 호출하지 않음")
def _r_cap_run(m):
    return f"한 번 실행에 쓸 수 있는 Claude 호출 {m['n']}회를 다 써서 더 부르지 않았습니다"


@_rule(r"실행 시간 상한\((?P<n>\d+)초\)을 넘어 호출하지 않음")
def _r_cap_time(m):
    return f"한 번 실행에 쓸 수 있는 시간 {m['n']}초를 넘어 더 부르지 않았습니다"


@_rule(r"오늘 서버의 Claude 호출 상한\((?P<n>\d+)회\)에 도달해 호출하지 않음 — 하루 상한")
def _r_cap_day(m):
    return f"오늘 서버에서 쓸 수 있는 Claude 호출 {m['n']}회를 다 써서 부르지 않았습니다(하루 상한)"


@_rule(r"Claude 호출 실패\(ClaudeFailed: (?P<e>.+)\)")
def _r_cc_err(m):
    return f"Claude 호출 실패({_conv(m['e'])})"


@_rule(r"Claude 판독 보류 — (?P<w>.+)\. 계산하지 않았고, 규칙 판독 결과로 자동으로 바꾸지 않았습니다\.")
def _r_hold_banner(m):
    return f"Claude 판독 보류 — {_conv(m['w'])}. 계산하지 않았고, 규칙 판독 결과로 자동으로 바꾸지 않았습니다."


@_rule(r"규칙·Claude 각각 읽어 같음")
def _r_who_agree(m):
    return "규칙과 Claude가 각각 읽었고 같음"


@_rule(r"규칙\(Claude 대조: (?P<s>.+)\)")
def _r_who_cc(m):
    return f"규칙(Claude와 맞춰 본 결과: {status_plain(m['s'])})"


@_rule(r"통과\(인용·값·조항\)")
def _r_check_ok(m):
    return "통과(계약서 문장·숫자·조항이 맞음)"


def crosscheck_lines(c: dict) -> list[tuple[str, str]]:
    """부속문서 대조 칸의 줄들: (쉬운 문장, 원래 문장). 원래 문장은 W 때 화면 문구 그대로."""
    from feeguard.terms import FIELD_KO
    out = [(f"**{_doc(c['doc'])}**: {say_status(c.get('status_ko'))}", f"**{c['doc']}**: {c.get('status_ko')}")]
    for d in c.get("diffs") or []:
        orig = f"- {d['label']}: 규칙 {d['rule']} / Claude {d['claude']}" + (f" — 원문 \"{d['quote']}\"" if d.get("quote") else "")
        try:
            easy = (f"- {label_plain(d['label'])}: {_side_value(str(d['rule']), '규칙')} / {_side_value(str(d['claude']), 'Claude')}"
                    + (f" — 계약서 원문 \"{d['quote']}\"" if d.get("quote") else ""))
        except _Unknown:
            easy = orig
        out.append((easy, orig))
    for r in c.get("rejected") or []:
        v = r.get("value")
        v = field_value(r["field"], v) if r.get("field") in FIELD_KO and v is not None else v
        v = "" if v is None else v
        orig = f"- 받지 않음(원문 대조 실패): Claude 값 {v} — {r.get('reason')}"
        try:
            easy = f"- 쓰지 않은 값: Claude가 읽은 값 {v}이(가) 계약서 문장과 맞지 않습니다 — {reason_plain(r.get('reason'))}"
        except _Unknown:
            easy = orig
        out.append((easy, orig))
    for p in c.get("proposals") or []:
        when = f" ({p['from']}부터)" if p.get("from") else ""
        what = f"{FIELD_KO.get(p['field'], p['field'])} {field_value(p['field'], p['value'])}{when}"
        orig = (f"- 제안값(확정 아님, 자동 입력 안 함): {what} — Claude 판독, 원문 대조 통과 — 원문 \"{p['quote']}\" "
                f"({c['doc']} §{p.get('section')}, {p.get('page')}쪽)")
        easy = (f"- 참고용 값(확정 아님, 자동으로 넣지 않음): {what} — Claude가 읽었고 계약서 문장과 맞음 — 원문 \"{p['quote']}\" "
                f"({_doc(c['doc'])} §{p.get('section')}, {p.get('page')}쪽)")
        out.append((easy, orig))
    if c.get("error"):
        orig = f"- 오류: {c['error']} → 대조할 수 없어 계산 보류"
        out.append((f"- 오류: {say(c['error'])} → 맞춰 볼 수 없어 계산하지 않고 멈췄습니다", orig))
    return out


def say_status(s) -> str:
    return STATUS_PLAIN.get(s, "" if s is None else str(s))


def crosscheck_known(c: dict) -> bool:
    """대조 칸의 모든 줄을 변환표가 알아보는지(시험용)."""
    if c.get("status_ko") not in STATUS_PLAIN:
        return False
    try:
        for d in c.get("diffs") or []:
            label_plain(d["label"]), _side_value(str(d["rule"]), "규칙"), _side_value(str(d["claude"]), "Claude")
        for r in c.get("rejected") or []:
            reason_plain(r.get("reason"))
    except _Unknown:
        return False
    return all(known(c["error"]) for _ in [0] if c.get("error"))
