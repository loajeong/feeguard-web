"""정답 테스트 v2 — 지표를 섞지 않고 따로 잰다 (외부 평가 5번).

  A. 금액 정확도   : 엔진 재계산액 = 독립 정답 계산기(oracle) 값인가 (분기 4항목, 기간 영향, 성과보수)
  B. 탐지          : 오류 분기를 잡았나 / 정상 분기를 잘못 잡았나
  C. 원인 진단     : 규칙 안 오류 → 정확한 원인 / 모호 사례 → '확정 불가'로 후보를 모두 냈나 / 규칙 밖 오류 → 원인을 지어내지 않고 사람에게 넘겼나
  D. 보류 판단     : 문서가 부족하거나 처음 보는 문체일 때 계산을 멈췄나 (틀린 조건으로 계산하면 실패)
  E. 추출 정확도   : 문체별(A·B=추출기 작성 대상, C=처음 보는 문체) 검증 통과 값이 정답과 같은가
  F. 누락·잘못된 정상 판정 (2026-12 외부 검증 대응):
       missing_quarters / missing_carry : 정답에는 있는데 결과에 없는 분기·성과보수 검사 (실패로 세고 분모에 남긴다)
       extra_quarters / extra_carry     : 정답에 없는데 결과에 있는 분기·성과보수 검사 (중복 보고서 등)
       false_clean_funds                : 정답에 오류가 있는데 보고서의 '확인 필요'가 0건인 펀드
       unverified_reported_clean        : 확인하지 못한 항목이 있는데 질의서에 '차이 없음'이라고 쓴 경우
                                          v3.1: 에이전트가 적은 값(n_unverified)이 아니라, 정답과 결과를 직접 대조해 판정한다
                                          (정답에 있는 분기·분배가 결과에 없거나, 검사 대장에 판정 못 한 항목이 있는데 '차이 없음')
       missed_error_items               : 정답상 오류인 분기·분배 가운데 결과가 '확인 필요'로 표시하지 않은 건수(거래 단위).
                                          다른 항목이 경고돼 펀드 전체는 '확인 필요'가 있어도, 놓친 거래는 여기서 센다(v3.1)
  성과보수는 정답 분배와 결과 분배(carries)를 날짜로 1:1 연결해 채점한다(대표 1건만 보지 않음, v3.1).
  결과의 대표값(carry)과 거래 목록(carries)이 어긋나면 inconsistent_results로 세고 그 펀드의 정답 분배를 모두 누락으로 본다.

평가 모드의 승인은 '스크립트 승인자'가 한다: 판단 보류가 없으면 승인, 있으면 멈춤. 사람의 실제 검토 품질은 이 점수에 들어 있지 않다.
"""
from __future__ import annotations

import json
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

from .runner import start
from .synth import generate, OUT_OF_RULE

MAP = {"investment_period_end": "ip_end", "mgmt_rate_ip": "rate_ip", "mgmt_rate_post": "rate_post"}


def _eq(a, b, tol="0.01"):
    return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal(tol)


def run_all(data_dir, work_dir, extractor_factory=None) -> dict:
    data_dir, work_dir = Path(data_dir), Path(work_dir)
    man = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    out = {}
    for f in man["funds"]:
        ex = extractor_factory() if extractor_factory else None
        _, st, _ = start(f["fund_id"], data_dir / f["dir"], mode="scripted", extractor=ex,
                         memory_dir=work_dir / "memory", db_path=work_dir / "ckpt.sqlite")
        out[f["fund_id"]] = st
    return out


def score(states: dict, truth: list) -> dict:
    T = {f["fund_id"]: f for f in truth}
    rows, c = [], Counter()
    for k in ("missing_quarters", "extra_quarters", "missing_carry", "extra_carry", "false_clean_funds", "unverified_reported_clean",
              "missed_error_items", "inconsistent_results", "funds_heldout", "funds_seen"):
        c[k] = 0                     # 0건이어도 결과에 항목이 보이도록(없는 것과 0건을 구분)
    ext_by_tpl = {}
    for fid, f in T.items():
        st = states[fid]
        status = st.get("status")
        # ---- E. 추출 정확도
        lx = next((v for k, v in (st.get("ext") or {}).items() if k.endswith("LPA")), {}) or {}
        tpl = f["template"]
        e = ext_by_tpl.setdefault(tpl, Counter())
        for k, v in lx.items():
            e["fields"] += 1
            if v is None:
                e["no_verified_value"] += 1
                continue
            tv = f["true_terms"][MAP.get(k, k)]
            same = (Decimal(v["value"]) == Decimal(tv)) if k in ("commitment",) or k.endswith(("rate_ip", "rate_post", "pct", "hurdle", "carry", "catchup")) else str(v["value"]) == str(tv)
            e["correct" if same else "WRONG_but_verified"] += 1
        # ---- D. 보류 판단
        if f["abstain"]:
            ok = status == "needs_human"
            c["abstain_expected"] += 1; c["abstain_correct"] += ok
            rows.append({"case": fid, "kind": "fund", "expect": "보류", "got": status, "ok": ok, "why": f["abstain"]})
            continue
        # v3.2: 처음 보는 문체(C) 펀드 수를 완료·보류와 관계없이 센다 → 화면의 '보류/전체' 분모가 실제 펀드 수가 된다
        # (v3.1은 완료된 C 펀드를 세는 키가 없어, 완료 1·보류 1이 1/1로 보였다 — 2026-12-12 재검증 사각지대)
        c["funds_heldout" if tpl == "C" else "funds_seen"] += 1
        if status != "done":
            c[f"fund_{status}_{'heldout' if tpl == 'C' else 'seen'}"] += 1
            rows.append({"case": fid, "kind": "fund", "expect": "완료(또는 처음 보는 문체면 보류 허용)", "got": status,
                         "ok": tpl == "C" and status == "needs_human", "why": st.get("stop_reason", "")[:120]})
            continue
        c["funds_done"] += 1
        res = st["results"]
        # ---- 잘못된 '이상 없음' 판정: 정답에는 오류가 있는데 보고서가 확인 필요 0건이면 실패로 센다
        truth_has_error = any(tq["errors"] for tq in f["quarters"]) or bool(f["carry"] and (f["carry"]["error"] or f["carry"]["history_error"]))
        n_reported = ((st.get("report") or {}).get("summary") or {}).get("n_issues", 0)
        c["false_clean_funds"] += truth_has_error and n_reported == 0
        # 확인하지 못한 항목이 있는데 질의서가 '차이 없음'이라고 쓴 경우 (있어서는 안 됨) — 정답과 결과를 직접 대조한다(v3.1)
        letter = (st.get("report") or {}).get("letter_md") or ""
        got_periods = {q["period"] for q in res["quarters"]}
        got_dates = [x["date"] for x in (res.get("carries") if res.get("carries") is not None else ([res["carry"]] if res.get("carry") else []))]
        truth_dates = [f["carry"].get("date", "2026-11-20")] if f["carry"] else []
        unverified = sum(tq["case"].split("-", 1)[1] not in got_periods for tq in f["quarters"]) \
            + sum(d not in got_dates for d in truth_dates) \
            + sum(cv.get("status") not in ("match", "mismatch") for cv in res.get("coverage", []))
        c["unverified_reported_clean"] += bool(unverified) and "No discrepancies identified" in letter
        # ---- A. 기간 영향 금액
        led = res["ledger"]
        imp_ok = _eq(led["net_fee_overbilled_total"], f["impact_truth"]["net_fee_overbilled_total"], "0.05") and \
            _eq(led["carryforward_shortfall_end"], f["impact_truth"]["carryforward_shortfall_end"], "0.05")
        c["impact_funds"] += 1; c["impact_exact"] += imp_ok
        # 분기는 순서(zip)가 아니라 '기간'으로 짝을 짓는다. 정답에 있는데 결과에 없는 분기는 실패로 센다(분모에서 빠지지 않음)
        by_period = {}
        for q in res["quarters"]:
            by_period.setdefault(q["period"], []).append(q)
        truth_periods = {tq["case"].split("-", 1)[1] for tq in f["quarters"]}
        c["extra_quarters"] += sum(len(v) for p, v in by_period.items() if p not in truth_periods) + \
            sum(len(v) - 1 for p, v in by_period.items() if p in truth_periods and len(v) > 1)
        for tq in f["quarters"]:
            period = tq["case"].split("-", 1)[1]
            q = (by_period.get(period) or [None])[0]
            if q is None:
                c["quarters"] += 1; c["missing_quarters"] += 1
                if tq["errors"]:
                    c["error_q"] += 1; c[f"{tq['class']}:missed"] += 1; c["missed_error_items"] += 1
                else:
                    c["clean_q"] += 1
                rows.append({"case": tq["case"], "kind": "quarter", "class": tq["class"], "errors": sorted(tq["errors"]),
                             "got": "MISSING", "candidates": [], "outcome": "MISSING", "amount_exact": False})
                continue
            c["quarters"] += 1
            amt_ok = all(_eq(q["expected"][k], tq["truth_local"][k]) for k in ("gross_fee", "offset_applied", "net_fee", "cf_end"))
            c["amount_exact"] += amt_ok
            truth_err = bool(tq["errors"])
            # ---- B. 탐지
            if truth_err:
                c["error_q"] += 1; c["detected"] += q["flag"]; c["missed_error_items"] += not q["flag"]
            else:
                c["clean_q"] += 1; c["false_positive"] += q["flag"]
            # ---- C. 원인 진단
            dg = q["diagnosis"]
            cands = [sorted(x["hypotheses"]) for x in dg["candidates"]]
            te = sorted(tq["errors"])
            cls = tq["class"]
            outcome = "true_negative" if not truth_err and not q["flag"] else "false_positive" if not truth_err else None
            if truth_err and not q["flag"]:
                outcome = "missed"
            elif truth_err:
                if cls == "out_of_rule":
                    outcome = "routed_to_human" if dg["status"] == "unexplained" else "FABRICATED_cause"
                elif cls == "ambiguous":
                    need = [te] + [sorted(x) for x in tq["equivalents"]]
                    outcome = "ambiguity_reported" if dg["status"] == "ambiguous" and all(n in cands for n in need) else \
                        ("MISDIAGNOSED" if dg["status"] == "explained" else "unexplained")
                else:
                    if dg["status"] == "explained" and cands == [te]:
                        outcome = "diagnosed_exact"
                    elif dg["status"] == "ambiguous" and te in cands:
                        outcome = "ambiguous_contains_truth"
                    elif dg["status"] == "unexplained":
                        outcome = "routed_to_human"
                    else:
                        outcome = "MISDIAGNOSED"
            c[f"{cls}:{outcome}"] += 1
            rows.append({"case": tq["case"], "kind": "quarter", "class": cls, "errors": te, "got": dg["status"],
                         "candidates": cands, "outcome": outcome, "amount_exact": amt_ok})
        # ---- 성과보수: 정답 분배와 결과 분배를 날짜로 1:1 연결한다(v3.1). 정답에 있는데 결과에 없으면 실패로 센다(분모에서 빠지지 않음)
        carries = res.get("carries") if res.get("carries") is not None else ([res["carry"]] if res.get("carry") else [])
        if res.get("carries") is not None and not ((res.get("carry") is None and not carries) or (carries and res.get("carry") == carries[-1])):
            # 결과 안의 대표값(carry)과 거래 목록(carries)이 서로 다르면 어느 쪽도 믿지 않고 모든 정답 분배를 누락으로 센다(보수적으로)
            c["inconsistent_results"] += 1
            carries = []
        truth_carries = [dict(f["carry"], date=f["carry"].get("date", "2026-11-20"))] if f["carry"] else []
        by_date = {}
        for x in carries:
            by_date.setdefault(x["date"], []).append(x)
        tdates = {t["date"] for t in truth_carries}
        c["extra_carry"] += sum(len(v) for d, v in by_date.items() if d not in tdates) + \
            sum(len(v) - 1 for d, v in by_date.items() if d in tdates and len(v) > 1)
        for tc in truth_carries:
            cr = (by_date.get(tc["date"]) or [None])[0]
            c["carry_cases"] += 1
            if cr is None:
                c["missing_carry"] += 1
                c["history_expected"] += tc["history_error"]
                c["missed_error_items"] += bool(tc["error"])
                rows.append({"case": f"{fid}-carry-{tc['date']}", "kind": "carry", "errors": [tc["error"]] if tc["error"] else [],
                             "got": "MISSING", "candidates": [], "outcome": "MISSING", "amount_exact": False})
                continue
            c["carry_amount_exact"] += _eq(cr["expected"]["gp_carry"], tc["truth_gp"])
            c["history_expected"] += tc["history_error"]; c["history_detected"] += tc["history_error"] and cr["history_flag"]
            c["history_false_flag"] += (not tc["history_error"]) and cr["history_flag"]
            err = tc["error"] if tc["error"] != "history" else None
            c["missed_error_items"] += bool(err) and not cr["flag"]
            c["missed_error_items"] += tc["history_error"] and not cr["history_flag"]
            cands = [x["hypotheses"][0] for x in cr["candidates"]]
            if not err:
                o = "true_negative" if not cr["flag"] else "false_positive"
            elif not cr["flag"]:
                o = "missed"
            elif tc["equivalents"]:
                o = "ambiguity_reported" if cr["status"] == "ambiguous" and err in cands else "MISDIAGNOSED"
            else:
                o = "diagnosed_exact" if cr["status"] == "explained" and cands == [err] else ("routed_to_human" if cr["status"] == "unexplained" else "MISDIAGNOSED")
            c[f"carry:{o}"] += 1
            rows.append({"case": f"{fid}-carry", "kind": "carry", "errors": [tc["error"]] if tc["error"] else [], "got": cr["status"],
                         "candidates": cands, "outcome": o, "amount_exact": _eq(cr["expected"]["gp_carry"], tc["truth_gp"])})
    summary = dict(sorted(c.items()))
    summary["extraction_by_template"] = {k: dict(v) for k, v in sorted(ext_by_tpl.items())}
    return {"summary": summary, "rows": rows}


def evaluate(seeds=(7,), extractor_factory=None) -> dict:
    allsum, per = Counter(), []
    rows0 = None
    for sd in seeds:
        d = Path(tempfile.mkdtemp(prefix=f"fg_eval_{sd}_"))
        generate(d / "data", seed=sd)
        states = run_all(d / "data", d / "work", extractor_factory)
        r = score(states, json.loads((d / "data" / "ground_truth.json").read_text(encoding="utf-8")))
        per.append({"seed": sd, **{k: v for k, v in r["summary"].items() if isinstance(v, int)}})
        for k, v in r["summary"].items():
            if isinstance(v, int):
                allsum[k] += v
        rows0 = rows0 or r
    from . import build_info
    return {"meta": build_info(), "seeds": list(seeds), "total": dict(sorted(allsum.items())), "per_seed": per,
            "first_seed_detail": rows0}
