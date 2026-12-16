"""분기 자본계정 보고서(PDF) 읽기 — T1 문서읽기의 보고서 버전.

1차 구현은 분기 데이터를 JSON으로 바로 넣었다(외부 평가 2번 지적).
2차는 운용사가 보낸 PDF 보고서에서 코드로 숫자를 읽는다. 보고서 양식이 정해진 항목명(ILPA 양식을 본뜬 라벨)을
쓰므로 LLM 없이 규칙으로 읽고, 필수 항목이 없으면 계산을 시작하지 않는다(종료 조건: 입력 불충분).
"""
from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

NUM = r"(-?[\d,]+\.\d{2})"


def _n(s: str) -> str:
    return s.replace(",", "")


def read_text(path: Path) -> str:
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages)
    return path.read_text(encoding="utf-8")


# ====================================================================== 줄 단위 판독 (v3.1, 2026-12 재평가 4.1 대응)
# v3까지는 '구역 제목'으로 분배를 찾고, 같은 항목 이름으로 누락을 셌다 → 제목·항목 이름이 조금만 달라도 둘이 함께 놓쳤다.
# v3.1은 보고서의 **모든 줄**을 아래 중 하나로 분류한다.
#   빈 줄 / 문서 제목 / 펀드 표기 / 머리말 항목 / 구역 제목 / 해당 구역의 알려진 항목
# 어디에도 속하지 않는 줄은 '판독하지 못한 줄'이다.
#   · 숫자(금액·날짜일 수 있음)가 들어 있으면 → 입력 중단. 이름을 모르는 분배·청구 항목이 조용히 빠지는 것을 막는다.
#   · 숫자가 없는 문장은 → 계산에 영향이 없으므로 중단하지 않고, 내부 검토 메모에 '판독하지 못한 문장'으로 남긴다.
# 알 수 없는 구역 제목, 구역 밖에 놓인 항목, 한 분배 구역 안의 날짜 중복도 입력 중단이다.
# 항목 이름은 대소문자·공백 차이를 같은 것으로 본다. 구역 제목의 구분 기호는 '-', '–', ':', '.' 등 어느 것이든 같은 것으로 본다.

_LABEL_SEP = r"\s*:\s*"
SECTION_HEAD = re.compile(r"^SECTION\s+([A-Z])\s*(?:[^\w\s]+\s*)?([A-Z][A-Z ]*?)\s*$", re.I)
SECTION_NAMES = {"INVESTED CAPITAL": "A", "MANAGEMENT FEE": "B", "DISTRIBUTION": "C"}
_SEC_KO = {None: "머리말", "A": "SECTION A 투자잔액 구역", "B": "SECTION B 관리보수 구역", "C": "SECTION C 분배 구역", "?": "알 수 없는 구역"}

# (구역, 표준 이름, 값 정규식). 구역 None = 머리말(첫 구역 제목 앞)
DATE = r"(\d{4}-\d{2}-\d{2})"
LINES = [
    (None, "Investor", r"(.+?)"),
    (None, "Reporting period", r"(\d{4}Q\d+)\s*\(" + DATE + r" to " + DATE + r"\)"),
    (None, "Currency", r"([A-Za-z]{3})"),
    ("A", "Invested capital, beginning of period", NUM),
    ("A", "Invested capital movement", DATE + r"\s+(\S+)\s+" + NUM),
    ("B", "Portfolio fees received by the Manager", NUM),
    ("B", "Organizational expenses allocated this period", NUM),
    ("B", "Organizational expenses allocated, cumulative prior", NUM),
    ("B", "Management fee (gross)", NUM),
    ("B", "Offset carryforward, beginning of period", NUM),
    ("B", "Portfolio fee offset credit", NUM),
    ("B", "Organizational expense excess credit", NUM),
    ("B", "Offset available", NUM),
    ("B", "Offset applied", NUM),
    ("B", "Management fee (net)", NUM),
    ("B", "Offset carryforward, end of period", NUM),
    ("C", "Distribution date", DATE),
    ("C", "Gross distributable proceeds", NUM),
    ("C", "Carried interest to General Partner", NUM),
    ("C", "Final distribution", r"(\S.*?)"),
    ("C", "Capital contribution", DATE + r"\s+" + NUM),
    ("C", "Prior distribution", DATE + r"\s+gross\s+" + NUM + r"\s+LP\s+" + NUM + r"\s+GP\s+" + NUM),
]
_LINE_RE = [(sec, name, re.compile(r"^" + r"\s+".join(map(re.escape, name.split())) + _LABEL_SEP + val + r"\s*$", re.I))
            for sec, name, val in LINES]
FUND_LINE = re.compile(r"^(.+?)\s*\(Fund\s+([A-Za-z0-9][A-Za-z0-9_\-]*)\)\s*$", re.I)
TITLE_LINE = re.compile(r"^CAPITAL\s+ACCOUNT\s+STATEMENT$", re.I)
FIELD_KEY = {"Invested capital, beginning of period": "ic_open", "Portfolio fees received by the Manager": "portfolio_fees",
             "Organizational expenses allocated this period": "org_expenses",
             "Organizational expenses allocated, cumulative prior": "org_expenses_cum_before"}
BILLED_KEY = {"Management fee (gross)": "gross_fee", "Offset carryforward, beginning of period": "cf_open",
              "Portfolio fee offset credit": "offset_credit", "Organizational expense excess credit": "org_credit",
              "Offset available": "available", "Offset applied": "offset_applied", "Management fee (net)": "net_fee",
              "Offset carryforward, end of period": "cf_end"}
YES, NO = {"yes"}, {"no"}


def classify_lines(text: str):
    """모든 줄을 분류한다. 반환: (분류 목록, 판독하지 못한 줄 목록). 분류 = (줄 번호, 종류, 구역, 이름, 값 튜플)."""
    rows, unknown, section = [], [], None
    seen_fund = False
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        h = SECTION_HEAD.match(line)
        if h:
            name = " ".join(h.group(2).upper().split())
            section = SECTION_NAMES.get(name, "?")
            rows.append((no, "section", section, name, (h.group(1).upper(),)))
            if section == "?":
                unknown.append((no, line, "알 수 없는 구역 제목"))
            continue
        hit = next(((sec, name, m) for sec, name, rx in _LINE_RE if (m := rx.match(line))), None)
        if hit:
            rows.append((no, "field", hit[0], hit[1], hit[2].groups()))
            continue
        if section is None and TITLE_LINE.match(line):
            rows.append((no, "title", None, "title", ()))
            continue
        if section is None and not seen_fund and (fm := FUND_LINE.match(line)):
            seen_fund = True
            rows.append((no, "fund", None, "fund", (fm.group(1), fm.group(2))))
            continue
        unknown.append((no, line, "숫자가 있는 판독 불가 줄" if re.search(r"\d", line) else "판독하지 못한 문장"))
    return rows, unknown


def _final_state(values: list[str]) -> str:
    """최종 분배 표시: yes / no / missing(표시 없음) / unreadable(Yes·No가 아님) / conflict(서로 다른 표시)."""
    if not values:
        return "missing"
    states = {"yes" if v.strip().lower() in YES else "no" if v.strip().lower() in NO else "unreadable" for v in values}
    if "unreadable" in states:
        return "unreadable"
    if len(states) > 1:
        return "conflict"
    # v3.2: 같은 표시가 두 번 나와도(예: No 두 줄) 정상으로 보지 않는다 — 어느 줄이 이 거래의 표시인지 확정할 수 없음
    return "duplicate" if len(values) > 1 else states.pop()


def parse_statement(path) -> dict:
    """반환: quarter(분기 숫자), distributions(분배 구역 전부, 0개 이상), identity(펀드·투자자·통화), sha256, issues,
    unparsed_text(숫자 없는 판독 불가 문장 — 계산에 쓰지 않으며 내부 메모에 표시), line_check(줄 분류 집계).
    issues가 있으면 collect 단계가 계산을 시작하지 않는다(입력 부족 종료)."""
    import hashlib
    raw = Path(path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    text = read_text(path)
    name = Path(path).name
    rows, unknown = classify_lines(text)
    issues = [f"{name} {no}행: {why} — '{line[:80]}'" for no, line, why in unknown if why != "판독하지 못한 문장"]
    unparsed_text = [f"{no}행: {line[:120]}" for no, line, why in unknown if why == "판독하지 못한 문장"]

    # ---- 구역 밖 항목·중복 항목 점검, 값 모으기
    header, fields, billed, ic_events, dists = {}, {}, {}, [], []
    fund = None
    cur = None                                         # 현재 분배 구역
    section = None
    for no, kind, sec, nm, vals in rows:
        if kind == "section":
            section = sec
            if sec == "C":
                cur = {"line": no, "fields": {}, "contributions": [], "prior_distributions": [], "final_values": []}
                dists.append(cur)
            else:
                cur = None
            continue
        if kind == "fund":
            fund = vals[1]
            continue
        if kind != "field":
            continue
        if sec != section:
            issues.append(f"{name} {no}행: '{nm}' 항목이 제자리({_SEC_KO.get(sec)})가 아닌 {_SEC_KO.get(section, section)}에 있음 "
                          "→ 어느 거래·구역의 값인지 확정할 수 없음")
            continue
        if sec is None:
            if nm in header:
                issues.append(f"{name} {no}행: 머리말 항목 '{nm}'가 두 번 나옴")
            header[nm] = vals
        elif sec == "A":
            if nm == "Invested capital movement":
                ic_events.append({"date": vals[0], "type": vals[1], "amount": _n(vals[2])})
            elif FIELD_KEY[nm] in fields:
                issues.append(f"{name} {no}행: '{nm}'가 두 번 나옴")
            else:
                fields[FIELD_KEY[nm]] = _n(vals[0])
        elif sec == "B":
            key, tgt = (FIELD_KEY[nm], fields) if nm in FIELD_KEY else (BILLED_KEY[nm], billed)
            if key in tgt:
                issues.append(f"{name} {no}행: '{nm}'가 두 번 나옴")
            tgt[key] = _n(vals[0])
        else:                                          # C 분배 구역
            if nm == "Final distribution":
                cur["final_values"].append(vals[0])
            elif nm == "Capital contribution":
                cur["contributions"].append({"date": vals[0], "amount": _n(vals[1])})
            elif nm == "Prior distribution":
                cur["prior_distributions"].append({"date": vals[0], "gross": _n(vals[1]), "lp_paid": _n(vals[2]), "gp_paid": _n(vals[3])})
            elif nm in cur["fields"]:
                issues.append(f"{name} {no}행: 한 분배 구역(시작 {cur['line']}행) 안에 '{nm}'가 두 번 나옴 → 거래를 나눌 수 없음")
            else:
                cur["fields"][nm] = vals[0]

    # ---- 머리말: 보고 기간, 신원 (2026-12 외부 검증 D)
    if "Reporting period" not in header:
        raise ValueError(f"{name}: 보고 기간을 찾지 못함")
    per, qs, qe = header["Reporting period"]
    q = {"period": per, "start": qs, "end": qe, "source": name}
    # 분기 라벨 검증: 달력 연도 기준 분기(Q1~Q4)만 지원하고, 라벨과 시작·종료일이 그 분기와 맞아야 한다(2026-12 재평가 5절 invalid_period)
    mq = re.fullmatch(r"(\d{4})Q([1-4])", per)
    if not mq:
        issues.append(f"{name}: 분기 라벨 '{per}'은(는) 달력 분기(YYYYQ1~Q4)가 아님 → 분기를 식별할 수 없음")
    else:
        import calendar
        y, k = int(mq.group(1)), int(mq.group(2))
        want = (f"{y}-{3 * k - 2:02d}-01", f"{y}-{3 * k:02d}-{calendar.monthrange(y, 3 * k)[1]:02d}")
        if (qs, qe) != want:
            issues.append(f"{name}: 분기 라벨 {per}과(와) 기간 {qs}~{qe}가 맞지 않음(달력 분기 {want[0]}~{want[1]}만 지원)")
    for lab, ok in (("펀드 표기 (Fund …)", fund), ("Investor", "Investor" in header), ("Currency", "Currency" in header)):
        if not ok:
            issues.append(f"필수 항목 누락: {lab}")
    identity = {"fund_ref": fund, "investor": header["Investor"][0].strip() if "Investor" in header else None,
                "currency": header["Currency"][0].upper() if "Currency" in header else None}
    for nm, key in FIELD_KEY.items():
        if key not in fields:
            issues.append(f"필수 항목 누락: {nm}")
        else:
            q[key] = fields[key]
    q["ic_events"] = ic_events
    q["billed"] = {}
    for nm, key in BILLED_KEY.items():
        if key not in billed:
            issues.append(f"필수 청구 항목 누락: {nm}")
        else:
            q["billed"][key] = billed[key]

    # ---- 분배: 구역마다 거래 1건. 식별자 = 보고서 지문 + 시작 줄 (같은 거래가 정확히 한 번 처리됐는지 대조하는 데 쓴다)
    out = []
    for n, d in enumerate(dists, 1):
        miss = [k for k in ("Distribution date", "Gross distributable proceeds", "Carried interest to General Partner") if k not in d["fields"]]
        if miss:
            issues.append(f"{name} 분배 구역 {n}({d['line']}행) 필수 항목 누락: {', '.join(miss)}")
            continue
        # ---- v3.2 거래 내용 점검(2026-12-12 재검증 결함 2·사각지대): 계산에 쓰기 '전에' 확인한다
        ddate = d["fields"]["Distribution date"]
        where = f"{name} 분배 구역 {n}({d['line']}행)"
        if not (qs <= ddate <= qe):
            issues.append(f"{where}: 분배일 {ddate}이(가) 보고 기간 {qs}~{qe} 밖 → 이 분기의 거래인지 확정할 수 없음")
        seen_prior = set()
        for pd in d["prior_distributions"]:
            key = (pd["date"], pd["gross"], pd["lp_paid"], pd["gp_paid"])
            if key in seen_prior:
                issues.append(f"{where}: 같은 과거 분배 줄({pd['date']}, 총 {pd['gross']})이 두 번 나옴 "
                              "→ 중복 기재인지 별개 거래인지 확정할 수 없어 계산하지 않음(운용사 확인)")
            seen_prior.add(key)
            if pd["date"] >= ddate:
                issues.append(f"{where}: 과거 분배 {pd['date']}이(가) 이번 분배일 {ddate}보다 앞서지 않음")
            if abs(Decimal(pd["lp_paid"]) + Decimal(pd["gp_paid"]) - Decimal(pd["gross"])) > Decimal("0.01"):
                issues.append(f"{where}: 과거 분배 {pd['date']}의 LP {pd['lp_paid']} + GP {pd['gp_paid']} ≠ 총분배 {pd['gross']}")
        state = _final_state(d["final_values"])
        out.append({"id": f"{sha[:12]}@L{d['line']}", "line": d["line"], "date": d["fields"]["Distribution date"],
                    "gross": _n(d["fields"]["Gross distributable proceeds"]),
                    "gp_carry_billed": _n(d["fields"]["Carried interest to General Partner"]),
                    "final": state == "yes", "final_state": state,
                    "contributions": d["contributions"], "prior_distributions": d["prior_distributions"]})
    line_check = {"lines_classified": len(rows), "distribution_sections": len(dists), "distributions_read": len(out),
                  "unparsed_numeric": sum(1 for u in unknown if u[2] != "판독하지 못한 문장"),
                  "unparsed_text": len(unparsed_text)}
    return {"quarter": q, "distributions": out, "identity": identity, "sha256": sha,
            "issues": issues, "unparsed_text": unparsed_text, "line_check": line_check, "text": text}
