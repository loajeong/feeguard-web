"""합성 문서 생성기 v2 (실제 LPA는 비공개이므로 시연·정답 테스트용으로 직접 만든다).

1차 대비 바뀐 점
  · 문체 3종: A·B는 오프라인 추출기가 맞춰 작성된 문체, C는 추출기가 본 적 없는 '표 형식 조건표'(held-out)
  · 문서 계층: 변경계약(시행일 있음), 이 투자자 전용 사이드레터, 키맨 사건 통지, 일부러 빠진 문서, MFN 조항
  · 분기보고서는 PDF로 만들고 에이전트가 PDF에서 숫자를 읽는다
  · 분기 중 투자 회수·상각(투자잔액 변동), 설립비용 한도 초과
  · 정답은 oracle.py(독립 구현)로 계산. 계산 엔진(calc.py)은 쓰지 않는다
  · 정답 라벨: 오류 유형, '원인이 모호한' 사례(두 설명이 같은 금액), 보류해야 하는 펀드, 기간 전체 경제적 영향
"""
from __future__ import annotations

import json
import random
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import oracle

Q = Decimal
PERIODS = [("2026Q1", "2026-01-01", "2026-03-31"), ("2026Q2", "2026-04-01", "2026-06-30"),
           ("2026Q3", "2026-07-01", "2026-09-30"), ("2026Q4", "2026-10-01", "2026-12-31")]
LP_NAME = "Korea Investment Corporation (synthetic test investor)"

IN_RULE = ["basis_switch_missed", "rate_step_missed", "day_count_360", "offset_missed", "offset_rate_50",
           "offset_rate_80", "offset_rate_100", "carryforward_dropped", "side_letter_ignored", "amendment_ignored",
           "key_person_ignored", "org_excess_not_reduced", "invested_capital_stale"]
FAMILY = {"basis_switch_missed": "basis", "rate_step_missed": "rate", "day_count_360": "daycount",
          "offset_missed": "offset", "offset_rate_50": "offset", "offset_rate_80": "offset", "offset_rate_100": "offset",
          "carryforward_dropped": "carryforward", "side_letter_ignored": "doc", "amendment_ignored": "doc",
          "key_person_ignored": "ipend", "org_excess_not_reduced": "org", "invested_capital_stale": "ic"}
OUT_OF_RULE = ["unexplained_charge", "commitment_overstated", "rate_typo"]
CARRY_ERRORS = ["hurdle_simple_interest", "carry_on_total_profit", "catchup_skipped"]

NUM_WORDS = {"0.5": "one-half of one", "0.25": "one-quarter of one", "1": "one", "1.25": "one and one-quarter",
             "1.5": "one and one-half", "1.75": "one and three-quarters", "2": "two", "7": "seven", "8": "eight",
             "80": "eighty", "100": "one hundred", "50": "fifty", "20": "twenty"}


def pct(x: Q) -> str:          # 0.0175 -> "1.75"
    s = f"{(Q(x) * 100).normalize():f}"
    return s


def words(x: Q) -> str:
    return NUM_WORDS.get(pct(x), pct(x))


def us_date(d: str) -> str:
    dd = date.fromisoformat(d)
    return dd.strftime("%B ") + str(dd.day) + dd.strftime(", %Y")


def uk_date(d: str) -> str:
    dd = date.fromisoformat(d)
    return f"{dd.day} " + dd.strftime("%B %Y")


def usd(x) -> str:
    return f"US${Q(x):,.0f}"


# ===================================================================== 계약서 문체
def lpa_A(f: dict, o: dict) -> str:
    kp = "Section 5.3 The Investment Period may be terminated early upon a Key Person Event as described in Section 12.2, effective on the date specified in the notice of such Key Person Event.\n\n"
    basis = ("on the aggregate Invested Capital attributable to such Limited Partner as of each day" if o["post_ip_basis"] == "invested_capital"
             else "on the Capital Commitment of the Limited Partner")
    return f"""AMENDED AND RESTATED LIMITED PARTNERSHIP AGREEMENT
{f['name']}
(the "Partnership")   Fund ID: {f['id']}

ARTICLE I - DEFINITIONS

Section 1.1 "Capital Commitment" means, with respect to the Limited Partner, the amount set forth opposite its name in Schedule A, being {usd(o['commitment'])}.

Section 1.2 "Initial Closing Date" means {us_date(o['initial_closing'])}.

Section 1.3 "Investment Period" means the period commencing on the Initial Closing Date and ending on {us_date(o['ip_end'])}, unless terminated earlier pursuant to Section 5.3.

Section 1.4 "Invested Capital" means the aggregate Capital Contributions used to fund the cost of Portfolio Investments that have not been Disposed of or written off.

Section 1.5 "Portfolio Fees" means all transaction, monitoring, directors', break-up and similar fees received by the General Partner, the Manager or any of their Affiliates from any Portfolio Company.

ARTICLE V - INVESTMENTS

Section 5.1 The Partnership shall not invest more than twenty percent (20%) of aggregate Capital Commitments in any single Portfolio Company.

{kp}ARTICLE VIII - MANAGEMENT FEE

Section 8.1 Management Fee. (a) The Manager shall be entitled to receive, from the commencement of the Partnership until the end of the Investment Period, a management fee at the rate of {pct(o['rate_ip'])}% per annum ({words(o['rate_ip'])} percent) calculated on the Capital Commitment of the Limited Partner.
(b) Thereafter, the management fee shall be calculated at the rate of {pct(o['rate_post'])}% per annum ({words(o['rate_post'])} percent) {basis}.
(c) Fees accrue on a daily basis using actual days elapsed over a {o['day_count']}-day year.

Section 8.2 Management Fee Offset. The management fee payable for any quarter shall be reduced (but not below zero) by an amount equal to {words(o['offset_pct'])} percent ({pct(o['offset_pct'])}%) of the Portfolio Fees received during such quarter. Any amount of such reduction not applied because it would reduce the management fee below zero shall be carried forward and applied against management fees payable in subsequent quarters.

Section 8.3 Organizational Expenses. The Partnership shall bear Organizational Expenses allocable to the Limited Partner up to a maximum of {words(o['org_cap_pct'])} percent ({pct(o['org_cap_pct'])}%) of its Capital Commitment; any excess shall reduce the management fee in the quarter in which it is incurred.

Section 8.4 Successor Funds. Nothing herein shall restrict the Manager from charging a management fee of up to two percent (2.00%) to any successor fund.

ARTICLE IX - DISTRIBUTIONS

Section 9.1 Distribution Waterfall. Distributable Proceeds shall be apportioned among the Partners and distributed as follows:
(a) Return of Capital and Preferred Return: first, one hundred percent (100%) to the Limited Partner until it has received an amount equal to its aggregate Capital Contributions plus a preferred return of {words(o['hurdle'])} percent ({pct(o['hurdle'])}%) per annum, compounded annually, on such Capital Contributions;
(b) General Partner Catch-Up: second, {words(o['catchup'])} percent ({pct(o['catchup'])}%) to the General Partner until the General Partner has received {words(o['carry'])} percent ({pct(o['carry'])}%) of the aggregate amounts distributed under clause (a) in excess of Capital Contributions and this clause (b);
(c) Carried Interest: thereafter, {pct(1 - o['carry'])}% to the Limited Partner and {pct(o['carry'])}% to the General Partner.

Section 9.2 Clawback. Upon the final distribution, the General Partner shall return any carried interest received in excess of the amount determined under Section 9.1 on a cumulative basis.

ARTICLE XIII - MISCELLANEOUS

Section 13.1 Side Letters. The General Partner may enter into side letters with individual Limited Partners which shall govern notwithstanding any provision of this Agreement.
"""


def lpa_B(f: dict, o: dict) -> str:
    basis = "Net Invested Capital" if o["post_ip_basis"] == "invested_capital" else "the Investor's Commitment"
    return f"""LIMITED PARTNERSHIP AGREEMENT
relating to {f['name']} (Fund reference {f['id']})

1. INTERPRETATION

1.1 "Commitment" means the amount committed by the Investor to the Partnership, being {usd(o['commitment'])}.

1.2 "First Closing" means {uk_date(o['initial_closing'])}.

1.3 "Commitment Period" means the period from the First Closing to and including {uk_date(o['ip_end'])}, subject to earlier termination under Clause 14 (Key Persons).

1.4 "Net Invested Capital" means the acquisition cost of Investments not yet realised or written off.

1.5 "Transaction Fees" means arrangement, monitoring, directors' and break fees received by the Manager or its Associates in connection with any Investment.

7. FEES AND EXPENSES

7.1 The Manager may charge successor vehicles an annual fee of up to two per cent. (2%) of commitments.

7.2 During the Commitment Period the Manager shall be paid an annual fee equal to {words(o['rate_ip'])} per cent. ({pct(o['rate_ip'])}%) of the Investor's Commitment.

7.3 Following the end of the Commitment Period, the annual fee shall be equal to {words(o['rate_post'])} per cent. ({pct(o['rate_post'])}%) of {basis}, determined daily.

7.4 The annual fee shall accrue from day to day and be computed on the basis of a {o['day_count']}-day year and the actual number of days elapsed.

7.5 {words(o['offset_pct']).capitalize()} per cent. ({pct(o['offset_pct'])}%) of all Transaction Fees received in a quarter shall be credited against the annual fee for that quarter, and any credit in excess of such fee shall be carried forward to subsequent quarters.

7.6 Establishment costs borne by the Partnership in respect of the Investor shall not exceed {pct(o['org_cap_pct'])}% of its Commitment; any excess shall be credited against the annual fee in the quarter in which it is incurred.

10. DISTRIBUTIONS

10.1 Distributions shall be made in the following order of priority: (i) first, to the Investor until it has received its contributed capital together with a preferred return of {pct(o['hurdle'])}% per annum compounded annually; (ii) secondly, {pct(o['catchup'])}% to the General Partner until it has received {pct(o['carry'])}% of all profits distributed under (i) and this (ii); (iii) thereafter, {pct(1 - o['carry'])}% to the Investor and {pct(o['carry'])}% to the General Partner.

10.2 At the end of the life of the Partnership the General Partner shall restore any excess carried interest (clawback).

14. KEY PERSONS

14.1 If a Key Person Event occurs, the Commitment Period shall terminate automatically on the date stated in the Manager's notice of that event.

16. SIDE LETTERS

16.1 Terms agreed with an individual Investor in a side letter shall prevail over this Agreement as regards that Investor.
"""


def lpa_C(f: dict, o: dict) -> str:
    """held-out 문체: 표 형식 조건표, 요율을 bp(베이시스포인트)로 표기."""
    basis = "Net Invested Capital" if o["post_ip_basis"] == "invested_capital" else "Commitments"
    bp = lambda x: f"{int(Q(x) * 10000)} bps"
    return f"""PRIVATE PLACEMENT - PARTNERSHIP DEED
{f['name']} | Deed no. {f['id']}

SCHEDULE 3 - KEY COMMERCIAL TERMS
Item | Term
3.1 Investor commitment | USD {Q(o['commitment']):,.0f}
3.2 First closing | {o['initial_closing']}
3.3 Investment period end | {o['ip_end']} (subject to Key Person provisions, Schedule 5)
3.4 Management fee - investment period | {bp(o['rate_ip'])} p.a. on Commitments
3.5 Management fee - post investment period | {bp(o['rate_post'])} p.a. on {basis}
3.6 Fee day count | Actual/{o['day_count']}
3.7 Fee offset | {pct(o['offset_pct'])} percent of Transaction Fees, excess carried forward
3.8 Formation cost cap | {bp(o['org_cap_pct'])} of Commitment; excess offsets fees
3.9 Hurdle | {pct(o['hurdle'])} percent p.a., compounded annually
3.10 GP catch-up | {pct(o['catchup'])} percent until GP holds {pct(o['carry'])} percent of profits
3.11 Carried interest split | {pct(1 - o['carry'])} / {pct(o['carry'])}
3.12 Successor fund fee cap | up to 200 bps

SCHEDULE 5 - KEY PERSONS
5.1 Upon a Key Person Event the investment period ends on the date notified by the Manager.
"""


def amendment_doc(f, a: dict, number: int, refers_to: int | None = None) -> str:
    ref = f" This Amendment No. {number} supplements Amendment No. {refers_to}, the terms of which remain in effect." if refers_to else ""
    return f"""AMENDMENT No. {number} TO THE LIMITED PARTNERSHIP AGREEMENT
{f['name']} (Fund {f['id']})

Effective Date: {a['effective']}.{ref}

1. With effect from the Effective Date, the management fee rate applicable after the end of the Investment Period is amended to {pct(a['value'])}% per annum, replacing the rate previously specified in the Agreement.

2. All other terms of the Agreement remain unchanged.
"""


def side_letter_doc(f, sl: dict, mfn: bool) -> str:
    lines = []
    if "rate_ip" in sl:
        lines.append(f"1. Notwithstanding the Agreement, the management fee payable by the Investor during the Investment Period shall be calculated at the rate of {pct(sl['rate_ip'])}% per annum.")
    if "rate_post" in sl:
        lines.append(f"2. Notwithstanding the Agreement, the management fee payable by the Investor after the Investment Period shall be calculated at the rate of {pct(sl['rate_post'])}% per annum.")
    if mfn:
        lines.append("3. Most Favoured Nation. The Investor shall be entitled to elect to receive the benefit of any more favourable management fee terms granted to any other investor of equal or smaller commitment, by written election within 30 days of disclosure.")
    body = "\n\n".join(lines)
    return f"""SIDE LETTER
To: {LP_NAME} (the "Investor")
Re: {f['name']} (Fund {f['id']})

This side letter applies solely to the Investor.

{body}
"""


def notice_doc(f, kp_date: str) -> str:
    return f"""NOTICE OF KEY PERSON EVENT
{f['name']} (Fund {f['id']})

The Manager hereby notifies the Limited Partners that a Key Person Event has occurred. In accordance with the Agreement, the Investment Period terminated on {kp_date}.

No new investments will be made except follow-on investments permitted under the Agreement.
"""


# ===================================================================== PDF
def _pdf(text: str, path: Path):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    try:
        pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    except Exception:
        pass
    c = canvas.Canvas(str(path), pagesize=A4)
    w, h = A4
    y = h - 50
    c.setFont("Helvetica", 9)
    import textwrap
    for para in text.split("\n"):
        for line in (textwrap.wrap(para, 105) or [""]):
            if y < 50:
                c.showPage(); c.setFont("Helvetica", 9); y = h - 50
            c.drawString(45, y, line)
            y -= 12
    c.save()


def statement_text(f, period, q, billed, dist) -> str:
    L = [f"CAPITAL ACCOUNT STATEMENT", f"{f['name']} (Fund {f['id']})", f"Investor: {LP_NAME}",
         f"Reporting period: {period} ({q['start']} to {q['end']})", "Currency: USD", "",
         "SECTION A - INVESTED CAPITAL",
         f"Invested capital, beginning of period: {Q(q['ic_open']):,.2f}"]
    for ev in q["ic_events"]:
        L.append(f"Invested capital movement: {ev['date']} {ev['type']} {Q(ev['amount']):,.2f}")
    L += ["", "SECTION B - MANAGEMENT FEE",
          f"Portfolio fees received by the Manager: {Q(q['portfolio_fees']):,.2f}",
          f"Organizational expenses allocated this period: {Q(q['org_expenses']):,.2f}",
          f"Organizational expenses allocated, cumulative prior: {Q(q['org_expenses_cum_before']):,.2f}",
          f"Management fee (gross): {billed['gross_fee']:,.2f}",
          f"Offset carryforward, beginning of period: {billed['cf_open']:,.2f}",
          f"Portfolio fee offset credit: {billed['offset_credit']:,.2f}",
          f"Organizational expense excess credit: {billed['org_credit']:,.2f}",
          f"Offset available: {billed['available']:,.2f}",
          f"Offset applied: {billed['offset_applied']:,.2f}",
          f"Management fee (net): {billed['net_fee']:,.2f}",
          f"Offset carryforward, end of period: {billed['cf_end']:,.2f}"]
    if dist:
        L += ["", "SECTION C - DISTRIBUTION",
              f"Distribution date: {dist['date']}",
              f"Gross distributable proceeds: {Q(dist['gross']):,.2f}",
              f"Carried interest to General Partner: {Q(dist['gp_carry_billed']):,.2f}",
              f"Final distribution: {'Yes' if dist.get('final') else 'No'}"]
        for c in dist["contributions"]:
            L.append(f"Capital contribution: {c['date']} {Q(c['amount']):,.2f}")
        for p in dist["prior_distributions"]:
            L.append(f"Prior distribution: {p['date']} gross {Q(p['gross']):,.2f} LP {Q(p['lp_paid']):,.2f} GP {Q(p['gp_paid']):,.2f}")
    return "\n".join(L) + "\n"


# ===================================================================== 펀드 설계
FUND_NAMES = ["Granite Peak Capital Partners IV", "Harborline Growth Fund III", "Northgate Infrastructure II",
              "Silverbirch Buyout Fund V", "Meridian Credit Opportunities II", "Lakestone Partners VI",
              "Crescent Ridge Equity III", "Oakhaven Capital Fund IV", "Bluewater Secondaries II",
              "Redcliff Growth Partners VII", "Ironwood Buyout Fund III", "Summit Arc Ventures II",
              "Tidewater Real Assets I", "Copperline Partners V", "Westbrook Special Situations II",
              "Pinecrest Capital Fund VIII"]


def fund_specs(rng: random.Random) -> list[dict]:
    """16개 펀드. 기능(사이드레터·변경계약·키맨·투자잔액 변동·설립비용·분배)을 골고루 배치."""
    S = []
    for i in range(16):
        fid = f"F{i + 1:02d}"
        tpl = "A" if i < 6 or i == 14 else ("B" if i < 12 or i == 15 else "C")
        commitment = Q(rng.choice([150, 200, 250, 300, 400, 500])) * Q(1_000_000)
        rate_ip = Q(rng.choice(["0.015", "0.0175", "0.02"]))
        o = {"commitment": commitment, "initial_closing": "2021-03-31", "ip_end": rng.choice(["2026-02-14", "2026-05-31", "2026-08-15", "2026-10-02"]),
             "rate_ip": rate_ip, "rate_post": Q(rng.choice(["0.01", "0.0125"])),
             "post_ip_basis": "invested_capital", "day_count": 365, "offset_pct": Q(rng.choice(["1", "0.8"])),
             "org_cap_pct": Q("0.0025"), "hurdle": Q(rng.choice(["0.07", "0.08"])), "carry": Q("0.2"), "catchup": Q("1"),
             "amendments": [], "side_letter": {}, "key_person_date": None}
        S.append({"id": fid, "name": FUND_NAMES[i], "template": tpl, "o": o, "features": [],
                  "ic_events": {}, "org": {}, "dist": False, "abstain": None, "mfn": False, "missing_ref": False})
    def feat(i, *names):
        S[i]["features"] += list(names)
    # 사이드레터
    for i in (1, 6, 15):
        S[i]["o"]["side_letter"] = {"rate_ip": S[i]["o"]["rate_ip"] - Q("0.0025")}
        feat(i, "side_letter")
    S[15]["mfn"] = True; S[15]["abstain"] = "MFN 조항: 다른 투자자 조건 선택권 행사 여부가 문서에 없음"
    # 변경계약 (투자기간 후 요율 인하, 7월 1일 시행)
    for i in (2, 7, 11, 14):
        S[i]["o"]["ip_end"] = "2025-12-31"
        S[i]["o"]["amendments"] = [{"effective": "2026-07-01", "field": "rate_post", "value": S[i]["o"]["rate_post"] - Q("0.0025")}]
        feat(i, "amendment")
    S[14]["missing_ref"] = True; S[14]["abstain"] = "Amendment No. 2가 참조하는 Amendment No. 1이 제공되지 않음"
    # 키맨 조기 종료
    for i in (3, 8):
        S[i]["o"]["ip_end"] = "2027-03-31"
        S[i]["o"]["key_person_date"] = "2026-05-20"
        feat(i, "key_person")
    # 분기 중 투자잔액 변동 (회수·상각)
    for i in (4, 6, 11, 0):
        S[i]["ic_events"] = {"2026Q2": [("2026-05-16", "Disposition")], "2026Q3": [("2026-08-10", "Write-off")],
                             "2026Q4": [("2026-11-03", "Disposition")]}
        feat(i, "ic_events")
    # 설립비용 한도 초과
    for i in (4, 9):
        S[i]["org"] = {"2026Q2": Q("0.6"), "2026Q3": Q("0.5")}    # 분기별 한도 대비 비율
        feat(i, "org_excess")
    # 분배(성과보수)
    for i in (0, 4, 7, 9, 10, 12):
        S[i]["dist"] = True
        feat(i, "distribution")
    # 원인이 모호한 사례: 투자기간 후, 약정액×후요율 = 투자잔액×투자기간요율이 되게 맞춘 펀드
    a = S[5]["o"]
    a["ip_end"] = "2025-09-30"; a["commitment"] = Q(400_000_000); a["rate_ip"] = Q("0.02"); a["rate_post"] = Q("0.01")
    S[5]["ic_fixed"] = Q(200_000_000)
    feat(5, "ambiguous_design")
    return S


def _quarters_for(s: dict, rng: random.Random) -> list[dict]:
    o, out = s["o"], []
    ic = s.get("ic_fixed") or (o["commitment"] * Q(str(round(rng.uniform(0.5, 0.75), 2)))).quantize(Q("1E6"))
    org_cum = (o["commitment"] * o["org_cap_pct"] * Q("0.9")).quantize(Q("1"))
    for period, st, en in PERIODS:
        evs = []
        for dd, typ in s["ic_events"].get(period, []):
            amt = -(ic * Q(str(round(rng.uniform(0.08, 0.2), 2)))).quantize(Q("1E5"))
            evs.append({"date": dd, "type": typ, "amount": str(amt)})
        org_q = (o["commitment"] * o["org_cap_pct"] * s["org"][period]).quantize(Q("1")) if period in s["org"] else Q(0)
        pf = Q(rng.choice([0, rng.randint(150, 900), rng.randint(900, 3000)])) * Q(1000)
        if s.get("ic_fixed"):
            pf = Q(0)
        q = {"period": period, "start": st, "end": en, "ic_open": str(ic), "ic_events": evs,
             "portfolio_fees": str(pf), "org_expenses": str(org_q), "org_expenses_cum_before": str(org_cum)}
        out.append(q)
        ic += sum((Q(e["amount"]) for e in evs), Q(0))
        org_cum += org_q
    return out


def _applicable(err: str, s: dict, o: dict, q: dict, opening) -> bool:
    base = oracle.quarter(o, q, opening)
    alt = oracle.quarter(o, q, opening, {err})
    return any(abs(alt[k] - base[k]) > max(Q(1), abs(base[k]) * Q("0.0001")) for k in ("gross_fee", "offset_applied", "net_fee", "cf_end"))


def _equivalents(o, q, opening, billed, true_errs) -> list[list[str]]:
    """oracle 기준으로, 참 오류와 '다른' 단일 가설이 같은 청구액을 재현하는지 확인 → 모호 사례 라벨."""
    if len(true_errs) != 1 or true_errs[0] not in IN_RULE:
        return []
    eq = []
    for e in IN_RULE:
        if e == true_errs[0]:
            continue
        alt = oracle.quarter(o, q, opening, {e})
        if all(abs(alt[k] - billed[k]) <= Q("0.05") for k in ("gross_fee", "offset_applied", "net_fee", "cf_end")):
            eq.append([e])
    return eq


def generate(out_dir: str | Path, seed: int = 7) -> dict:
    rng = random.Random(seed)
    root = Path(out_dir)
    (root / "funds").mkdir(parents=True, exist_ok=True)
    specs = fund_specs(rng)
    # 분기 오류 계획 풀: 정상 / 단일(규칙 안) / 2개 조합 / 규칙 밖
    pool = (["none"] * 14 + [[e] for e in IN_RULE] + [[e] for e in IN_RULE if e in ("day_count_360", "offset_missed", "carryforward_dropped", "basis_switch_missed", "rate_step_missed")]
            + [["rate_step_missed", "offset_missed"], ["day_count_360", "carryforward_dropped"], ["basis_switch_missed", "offset_rate_50"],
               ["side_letter_ignored", "day_count_360"], ["invested_capital_stale", "offset_missed"]]
            + [[e] for e in OUT_OF_RULE] * 2)
    rng.shuffle(pool)
    truth_cases, manifest = [], {"seed": seed, "funds": []}
    for s in specs:
        o = s["o"]
        fdir = root / "funds" / s["id"]
        (fdir / "documents").mkdir(parents=True, exist_ok=True)
        (fdir / "statements").mkdir(parents=True, exist_ok=True)
        docs = []
        lpa = {"A": lpa_A, "B": lpa_B, "C": lpa_C}[s["template"]](s, o)
        docs.append(("01_LPA", lpa))
        if o["amendments"]:
            a = o["amendments"][0]
            if s["missing_ref"]:
                docs.append(("02_Amendment_No2", amendment_doc(s, a, 2, refers_to=1)))
            else:
                docs.append(("02_Amendment_No1", amendment_doc(s, a, 1)))
        if o["side_letter"]:
            docs.append(("03_Side_Letter", side_letter_doc(s, o["side_letter"], s["mfn"])))
        if o["key_person_date"]:
            docs.append(("04_Key_Person_Notice", notice_doc(s, o["key_person_date"])))
        for name, text in docs:
            (fdir / "documents" / f"{name}.txt").write_text(text, encoding="utf-8")
            _pdf(text, fdir / "documents" / f"{name}.pdf")
        # ---- 분기 보고서
        quarters = _quarters_for(s, rng)
        billed_prev_cf = Q(0)
        shadow_cf = Q(0)
        net_over_true = Q(0)
        fund_truth = {"fund_id": s["id"], "template": s["template"], "features": s["features"], "abstain": s["abstain"],
                      "true_terms": {k: (str(v) if not isinstance(v, (list, dict)) else json.loads(json.dumps(v, default=str)))
                                     for k, v in o.items()},
                      "quarters": [], "carry": None}
        for qi, q in enumerate(quarters):
            opening = billed_prev_cf
            plan = []
            if not s["abstain"]:
                for k, p in enumerate(pool):
                    if p == "none":
                        pool.pop(k); break
                    if all((e in OUT_OF_RULE) or _applicable(e, s, o, q, opening) for e in p):
                        pool.pop(k); plan = list(p); break
            if s.get("ic_fixed") and q["period"] == "2026Q2":
                plan = ["basis_switch_missed"]          # 모호 사례로 설계된 분기
            if "unexplained_charge" in plan:
                q["_unexplained"] = str(Q(rng.randint(15, 90)) * Q(1000))
            billed = oracle.quarter(o, q, opening, set(plan))
            truth_local = oracle.quarter(o, q, opening)
            material = any(abs(billed[k] - truth_local[k]) > max(Q(1), abs(truth_local[k]) * Q("0.0001"))
                           for k in ("gross_fee", "offset_applied", "net_fee", "cf_end"))
            if plan and not material:
                plan, billed = [], truth_local
            shadow = oracle.quarter(o, q, shadow_cf)
            net_over_true += billed["net_fee"] - shadow["net_fee"]
            shadow_cf = shadow["cf_end"]
            billed_prev_cf = billed["cf_end"]
            cls = ("none" if not plan else "out_of_rule" if any(e in OUT_OF_RULE for e in plan)
                   else "combo" if len(plan) > 1 else "single")
            eq = _equivalents(o, q, opening, billed, plan)
            if eq:
                cls = "ambiguous"
            fund_truth["quarters"].append({"case": f"{s['id']}-{q['period']}", "errors": plan, "class": cls,
                                           "equivalents": eq, "truth_local": {k: str(v) for k, v in truth_local.items()},
                                           "billed": {k: str(v) for k, v in billed.items()}})
            q["billed"] = {k: v for k, v in billed.items()}
        fund_truth["impact_truth"] = {"net_fee_overbilled_total": str(oracle.r2(net_over_true)),
                                      "carryforward_shortfall_end": str(oracle.r2(shadow_cf - billed_prev_cf))}
        # ---- 분배(4분기)
        dist = None
        if s["dist"]:
            contribs = [{"date": "2022-03-15", "amount": str((o["commitment"] * Q("0.3")).quantize(Q("1")))},
                        {"date": "2023-06-30", "amount": str((o["commitment"] * Q("0.25")).quantize(Q("1")))},
                        {"date": "2024-03-31", "amount": str((o["commitment"] * Q("0.15")).quantize(Q("1")))}]
            paid_in = sum(Q(c["amount"]) for c in contribs)
            prior_gross = (paid_in * Q(str(round(rng.uniform(0.35, 0.6), 2)))).quantize(Q("1"))
            prior = [("2025-12-15", prior_gross)]
            # 이번 분배가 '기준수익 → 캐치업' 경계 근처에 오도록 규모를 정한다 (oracle로 계산; 엔진 미사용)
            led = oracle.Ledger(o, contribs)
            lp0, gp0 = led.split(date(2025, 12, 15), prior_gross)
            led.book(date(2025, 12, 15), lp0, gp0)
            need = led.hurdle_balance(date(2026, 11, 20))
            profit = prior_gross + need - paid_in
            catch = o["carry"] * profit / (o["catchup"] - o["carry"])
            gross = (need + catch * Q(str(round(rng.uniform(0.2, 0.9), 2)))).quantize(Q("1"))
            cerr = {0: None, 4: "hurdle_simple_interest", 7: "carry_on_total_profit", 9: "catchup_skipped",
                    10: "history", 12: "hurdle_simple_interest"}[specs.index(s)]
            truth = oracle.carry(o, contribs, prior, "2026-11-20", gross)
            mode = cerr if cerr in CARRY_ERRORS else None
            billed_c = oracle.carry(o, contribs, prior, "2026-11-20", gross, mode)
            hist_gp = list(truth["history_gp"])
            if cerr == "history":
                hist_gp[0] += Q(rng.randint(200, 900)) * Q(1000)     # 과거 분배 때 GP가 더 가져간 이력
            if mode and abs(billed_c["gp_carry"] - truth["gp_carry"]) <= Q(1):
                cerr, mode, billed_c = None, None, truth             # 이번 분배에 영향 없는 오류면 정상으로 라벨
            ceq = []
            if mode:
                for alt in CARRY_ERRORS:
                    if alt != mode and abs(oracle.carry(o, contribs, prior, "2026-11-20", gross, alt)["gp_carry"] - billed_c["gp_carry"]) <= Q("0.05"):
                        ceq.append([alt])
            dist = {"date": "2026-11-20", "gross": str(gross), "gp_carry_billed": str(billed_c["gp_carry"]), "final": False,
                    "contributions": contribs,
                    "prior_distributions": [{"date": pd, "gross": str(pg), "gp_paid": str(hg), "lp_paid": str(Q(pg) - hg)}
                                            for (pd, pg), hg in zip(prior, hist_gp)]}
            fund_truth["carry"] = {"date": dist["date"], "error": cerr, "equivalents": ceq, "truth_gp": str(truth["gp_carry"]),
                                   "billed_gp": str(billed_c["gp_carry"]), "history_error": cerr == "history"}
        for qi, q in enumerate(quarters):
            d = dist if (dist and q["period"] == "2026Q4") else None
            text = statement_text(s, q["period"], q, q["billed"], d)
            (fdir / "statements" / f"{q['period']}.txt").write_text(text, encoding="utf-8")
            _pdf(text, fdir / "statements" / f"{q['period']}.pdf")
        truth_cases.append(fund_truth)
        manifest["funds"].append({"fund_id": s["id"], "name": s["name"], "template": s["template"],
                                  "features": s["features"], "dir": f"funds/{s['id']}"})
    (root / "ground_truth.json").write_text(json.dumps(truth_cases, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return manifest


# ===================================================================== MFN 행사 여부 근거 자료(시험·시연용, v3.1)
def write_mfn_evidence(fund_dir, exercised: bool = False, name: str = "MFN_Election_Confirmation", *, date: str = "2026-10-01",
                       period: tuple | None = None, investor: str = LP_NAME, cc: str | None = None) -> dict:
    """시험·시연용 합성 'MFN 행사 여부 확인서'를 펀드 폴더의 evidence/에 만든다(계약 문서 폴더가 아니므로 조건 결정에 쓰이지 않음).
    실제 투자자 서신이 아님을 문서 첫 줄에 밝힌다. 반환: 승인 입력에 쓰는 근거 지정값(file·page·quote).
    기본값(2026-10-01자, 'for the period under review')은 v3.3.0과 같은 문서다(외부 평가 F16 반례 재현용, 바꾸지 않음).
    v3.4 선택 인자: date(확인일), period=(시작, 끝)(문장에 증명 기간 명시), investor(확인 대상), cc(참조란)."""
    fund_dir = Path(fund_dir)
    fid = fund_dir.name
    if period:
        tail = f"for the period from {period[0]} to {period[1]}"
        sentence = (f"The Investor confirms that it has not exercised its most favoured nation election under the Side Letter {tail}."
                    if not exercised else
                    f"The Investor confirms that it has exercised its most favoured nation election under the Side Letter {tail}.")
    else:
        sentence = ("The Investor confirms that it has not exercised its most favoured nation election under the Side Letter "
                    "for the period under review." if not exercised else
                    "The Investor confirms that it has exercised its most favoured nation election under the Side Letter.")
    head = ["MFN ELECTION CONFIRMATION (SYNTHETIC TEST DOCUMENT - NOT A REAL INVESTOR LETTER)",
            f"Investor: {investor}", f"Fund: (Fund {fid})", f"Date: {date}"] + ([f"cc: {cc}"] if cc else [])
    text = "\n".join(head + ["", f"1. {sentence}"]) + "\n"
    out = fund_dir / "evidence" / f"{name}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    _pdf(text, out)
    return {"file": str(out), "page": 1, "quote": sentence}
