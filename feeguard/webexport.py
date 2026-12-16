"""웹 데모용 실행 기록 만들기.

웹 데모는 Python이 브라우저에서 돌지 않으므로 '실제 실행 기록을 재생'하는 화면이다(외부 평가 2번 지적을 화면에 명시).
여기서 만드는 기록은 전부 이 패키지의 에이전트를 실제로 실행한 결과다.
  · 16개 펀드: 평가 모드(스크립트 승인자) 실행. F01은 시연용 환각 주입
  · F16: 그래프가 실제로 중단·재개된다. 다만 승인 입력은 사람이 아니라 이 스크립트가 넣는다(합성 증빙자료로 사람 승인을 모의)
  · F03: 승인 후 변경계약 No.2를 추가해 다시 실행 → 문서 지문이 바뀌어 기존 승인을 쓰지 않는 장면
  · F02: 같은 문서로 다시 실행 → 장기 메모리 재사용
"""
from __future__ import annotations

import json
import shutil
import tempfile
from decimal import Decimal
from pathlib import Path

from .docs import read_document
from .extract import HallucinationInjector
from .runner import start, resume
from .synth import generate, amendment_doc

ROOT = Path(__file__).resolve().parents[1]


def _pack(key, title, label, st, fund_dir):
    docs = []
    for d in st.get("docs", []):
        doc = read_document(d["path"])
        docs.append({"doc_id": d["doc_id"], "kind": d.get("kind", doc.kind), "text": doc.text})
    # v3.2: 분기 보고서(청구 금액의 원문)와 승인에 쓴 근거 자료도 원문 탭에서 볼 수 있게 넣는다
    # (v3.1 화면에는 계약 문서만 있어, 청구액을 어느 원문에서 읽었는지 화면에서 확인할 수 없었다 — 재검증 4절)
    from .statements import read_text
    for x in st.get("statements", []):
        docs.append({"doc_id": f"보고서 {x['quarter']['period']} ({Path(x['path']).name})", "kind": "statement", "text": read_text(x["path"])})
    for r in (st.get("approval") or {}).get("resolutions", []):
        ev = r.get("evidence") if isinstance(r, dict) else None
        if isinstance(ev, dict) and ev.get("path") and Path(ev["path"]).exists():
            docs.append({"doc_id": f"승인 근거 ({ev['file']}) — 시연용 합성 문서", "kind": "evidence", "text": read_document(ev["path"]).text})
    keep = {k: st.get(k) for k in ("fund_id", "status", "stop_reason", "events", "approval", "resolution", "results",
                                   "terms_source", "extractor")}
    keep["letter"] = (st.get("report") or {}).get("letter_md")          # 운용사 질의서 초안(외부용)
    keep["review"] = (st.get("report") or {}).get("review_md")          # 내부 검토 메모
    keep["summary"] = (st.get("report") or {}).get("summary")
    keep["statements"] = [x["quarter"]["period"] + (f" +분배 {len(x['distributions'])}건" if x.get("distributions") else "") for x in st.get("statements", []) if "quarter" in x]
    return {"key": key, "title": title, "label": label, "docs": docs, **keep}


def load_matching(eval_path, attack_path):
    """평가·공격 결과를 읽되, 지금 코드와 같은 코드(지문)로 만든 것만 받는다(v3.1, 평가자 보완 ⑧).
    다른 버전의 수치가 새 버전의 성과로 보이는 일을 막는다. 맞지 않으면 다시 실행하라고 멈춘다."""
    from . import code_fingerprint
    cur = code_fingerprint()
    out = []
    for p, cmd in ((Path(eval_path), "python -m feeguard evaluate --seeds 10"), (Path(attack_path), "python -m feeguard attack")):
        if not p.exists():
            raise SystemExit(f"{p.name}가 없습니다 → 먼저 '{cmd}' 실행")
        d = json.loads(p.read_text(encoding="utf-8"))
        fp = (d.get("meta") or {}).get("code_fingerprint")
        if fp != cur:
            raise SystemExit(f"{p.name}는 다른 코드로 만든 결과입니다(지문 {str(fp)[:12]}… ≠ 현재 {cur[:12]}…) → '{cmd}'로 다시 만드세요")
        out.append(d)
    return out


def export(eval_data: dict | None = None, attack_data: dict | None = None) -> str:
    tmp = Path(tempfile.mkdtemp(prefix="fg_web_"))
    data = tmp / "data"
    man = generate(data, seed=7)
    truth = json.loads((data / "ground_truth.json").read_text(encoding="utf-8"))
    # v3.4: 웹 재생 기록은 항상 의뢰 기간을 명시해 실행한다(합성 자료 시드 7은 모든 펀드가 2026Q1~Q4). 미지정 모드는 하위 호환용으로만 남김
    kw = dict(memory_dir=tmp / "memory", db_path=tmp / "ckpt.sqlite", review_period=("2026-01-01", "2026-12-31"))
    runs = []
    names = {f["fund_id"]: f["name"] for f in man["funds"]}
    feats = {f["fund_id"]: f["features"] + [f"문체 {f['template']}"] for f in man["funds"]}
    for f in man["funds"]:
        fid = f["fund_id"]
        if fid == "F16":
            continue
        ex = HallucinationInjector() if fid == "F01" else None
        _, st, _ = start(fid, data / f["dir"], mode="scripted", extractor=ex, **kw)
        lab = "평가 모드 실행" + (" · 시연용 환각 주입" if fid == "F01" else "")
        runs.append(_pack(fid, f"{fid} {names[fid]}", lab, st, data / f["dir"]))
    # F16: 실제 중단·재개
    rid, st, pend = start("F16", data / "funds/F16", mode="interactive", **kw)
    st, pend = resume(rid, {"decision": "approve", "approver": "", "edits": []}, kw["db_path"])
    # ※ v3.4: 아래 동봉 함수 기본값(2026-10-01자) 확인서는 연말까지 증명하지 못해 거부된다 → 이 장면은 '완료'가 아니라
    #   '승인 재요청(기간 부족)'으로 끝난다. 확인서를 바꿀지와 재생 기록 재생성은 별도 결정(이번 변경에서 다시 만들지 않음)
    # MFN 근거: 시연용 합성 확인서(문서 첫 줄에 '합성 시험 문서, 실제 투자자 서신 아님' 표기)를 만들어 파일·쪽·원문 인용으로 지정(v3.1)
    from .synth import write_mfn_evidence
    evid = write_mfn_evidence(data / "funds/F16")
    st, pend = resume(rid, {"decision": "approve", "approver": "시연 승인자(스크립트 자동 입력)", "comment": "MFN 미행사 확인 후 승인(시연용 합성 근거 문서)",
                            "resolutions": [{"issue_id": i["id"], "mfn_exercised": "no", "evidence": evid}
                                            for i in pend["issues"] if i["level"] == "blocker" and i["concept"] == "mfn"]}, kw["db_path"])
    runs.append(_pack("F16", f"F16 {names['F16']}", "중단 → 승인 입력 모의(합성 증빙) → 재개", st, data / "funds/F16"))
    # F02 재실행: 메모리 재사용
    _, st, _ = start("F02", data / "funds/F02", mode="scripted", **kw)
    runs.append(_pack("F02-rerun", f"F02 {names['F02']} (같은 문서로 재실행)", "장기 메모리 재사용", st, data / "funds/F02"))
    # F03 문서 변경
    f03 = data / "funds/F03"
    (f03 / "documents" / "02b_Amendment_No2.txt").write_text(
        amendment_doc({"name": names["F03"], "id": "F03"}, {"effective": "2026-10-01", "value": Decimal("0.005")}, 2), encoding="utf-8")
    _, st, _ = start("F03", f03, mode="scripted", **kw)
    runs.append(_pack("F03-docchange", f"F03 {names['F03']} (변경계약 No.2 추가 후)", "문서 변경 → 기존 승인 무효·재승인", st, f03))
    order = {r["key"]: i for i, r in enumerate(runs)}
    payload = {"runs": runs, "features": feats, "truth": {t["fund_id"]: {"abstain": t["abstain"], "quarters": [
        {"case": q["case"], "errors": q["errors"], "class": q["class"]} for q in t["quarters"]], "carry": t["carry"]} for t in truth}}
    from . import build_info
    payload["build"] = build_info()                                   # 이 재생 화면을 만든 코드의 버전·지문
    if eval_data:
        ev = eval_data
        payload["evaluation"] = {"meta": ev.get("meta"), "seeds": ev["seeds"], "total": ev["total"],
                                 "extraction": ev["first_seed_detail"]["summary"]["extraction_by_template"],
                                 "rows": ev["first_seed_detail"]["rows"]}
    payload["attack"] = (attack_data or {}).get("stats", {})
    payload["attack_meta"] = (attack_data or {}).get("meta")
    out = ROOT / "output" / "web_payload.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    return f"{out} ({out.stat().st_size // 1024} KB, 실행 {len(runs)}개)"
