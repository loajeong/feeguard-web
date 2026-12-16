"""T1 문서 읽기 + T2 조항 검색.

· PDF/텍스트를 읽어 조항 단위로 자른다(조항 번호·페이지를 붙여 나중에 근거로 인용).
· 문서 종류(LPA·변경계약·사이드레터·통지)를 제목으로 판별한다.
· 하이브리드 검색: 키워드 검색(BM25) + 보조 검색을 순위 결합(RRF)한다.
  보조 검색은 다국어 임베딩 모델(BGE-M3 등)을 쓰도록 만들었지만, 이 작업 환경에서는 모델을 내려받을 수 없어
  문자 n-gram 유사도로 대신한다. 어느 쪽을 썼는지 실행 로그에 그대로 남긴다(외부 평가 2번).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .statements import read_text

STRUCT_RE = re.compile(
    r"^(Section\s+\d+(\.\d+)?\b|ARTICLE\s|\d+\.\d+\s|\d+\.\s|\([a-z]\)\s|\([ivx]+\)\s|Effective Date:|SCHEDULE\s|Item \|"
    r"|[A-Z][A-Z \-&,.()]{6,}$)")
SECTION_RE = re.compile(r"^(Section\s+\d+(?:\.\d+)?|\d+\.\d+|\d+\.(?=\s))")
# 문서 종류는 제목(첫 블록들)으로 판별한다. v3.2: 대소문자·공백 차이를 같은 것으로 본다
# (v3.1까지는 'SIDE LETTER'만 인식해 'Side Letter' 제목의 문서가 미분류로 빠진 채 계산이 끝났다 — 2026-12-12 재검증 결함 1).
DOC_TYPES = [("amendment", r"^AMENDMENT\s+No\.\s*(\d+)"), ("side_letter", r"^SIDE\s+LETTER\b"),
             ("notice", r"^NOTICE\s+OF\s+KEY\s+PERSON\s+EVENT\b"),
             ("lpa", r"(LIMITED\s+PARTNERSHIP\s+AGREEMENT|PARTNERSHIP\s+DEED)")]
_TITLE_RE = re.compile("|".join(p for _, p in DOC_TYPES), re.I)


def _is_upper_title(line: str) -> bool:
    """기존(전부 대문자) 제목인지. 'AMENDMENT No. 1 TO THE …'의 'No.'처럼 관용적으로 섞이는 소문자는 대문자 제목으로 본다."""
    return re.sub(r"\bNo\.", "NO.", line).isupper()


@dataclass
class Clause:
    doc_id: str
    section: str
    text: str
    page: int = 1


@dataclass
class Document:
    doc_id: str
    path: str
    kind: str
    text: str
    clauses: list = field(default_factory=list)
    sha256: str = ""
    number: int | None = None
    pages: int = 1


def _lines_with_pages(path: Path):
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            for i, p in enumerate(pdf.pages, 1):
                for ln in (p.extract_text() or "").split("\n"):
                    yield i, ln
    else:
        for ln in path.read_text(encoding="utf-8").split("\n"):
            yield 1, ln


def read_document(path) -> Document:
    path = Path(path)
    raw = path.read_bytes()
    blocks: list[list] = []          # [page, text]
    title_split, first_line = False, None
    for page, ln in _lines_with_pages(path):
        ln = ln.strip()
        if not ln:
            if blocks and blocks[-1][1]:
                blocks.append([page, ""])          # 빈 줄 = 문단 끝 (텍스트 파일)
            continue
        if first_line is None:
            first_line = ln
        if not blocks or STRUCT_RE.match(ln) or not blocks[-1][1]:
            blocks.append([page, ln])
        elif len(blocks) == 1 and blocks[0][1] == first_line and not _is_upper_title(first_line) and _TITLE_RE.match(first_line):
            title_split = True                     # 대문자가 아닌 제목 줄(v3.2): 제목만 한 블록으로 두고 조항으로 세지 않는다.
            blocks.append([page, ln])              # (전부 대문자인 기존 제목의 처리는 그대로 둔다 → 기존 문서의 판독 결과 불변)
        else:
            blocks[-1][1] += " " + ln              # PDF 줄바꿈으로 끊긴 문장을 다시 잇는다
    blocks = [b for b in blocks if b[1]]
    text = "\n".join(b[1] for b in blocks)
    kind, number = "unknown", None
    head = "\n".join(b[1] for b in blocks[:3])
    for k, pat in DOC_TYPES:
        m = re.search(pat, head, re.M | re.I)
        if m:
            kind = k
            number = int(m.group(1)) if k == "amendment" else None
            break
    clauses, cur = [], None
    for bi, (page, b) in enumerate(blocks):
        if bi == 0 and title_split:
            continue                                # 대문자가 아닌 제목 줄은 조항이 아니다
        m = SECTION_RE.match(b)
        if m or b.startswith(("3.", "5.")) and "|" in b:
            sec = m.group(1) if m else b.split()[0]
            cur = Clause(path.stem, sec.rstrip("."), b, page)
            clauses.append(cur)
        elif re.match(r"^\([a-z]\)|^\([ivx]+\)", b) and cur:
            cur.text += "\n" + b                    # (a)(b) 하위 항목은 같은 조항에 붙인다
        elif cur and not b.isupper():
            cur.text += "\n" + b
        else:
            cur = None
            if not b.isupper():
                clauses.append(Clause(path.stem, f"¶{len(clauses) + 1}", b, page))
    pages = max((c.page for c in clauses), default=1)
    return Document(path.stem, str(path), kind, text, clauses, hashlib.sha256(raw).hexdigest(), number, pages)


# ------------------------------------------------------------------ 검색
_TOK = re.compile(r"[a-z0-9]+")


def tokenize(s: str) -> list[str]:
    return _TOK.findall(s.lower())


class HybridIndex:
    def __init__(self, clauses: list[Clause]):
        from rank_bm25 import BM25Okapi
        self.clauses = clauses
        self.bm25 = BM25Okapi([tokenize(c.text) or ["_"] for c in clauses])
        self.dense = None
        self.mode = "BM25 + 문자 n-gram(임베딩 대체)"
        try:                                   # 임베딩 모델이 있으면 사용 (이 환경에는 없음)
            from sentence_transformers import SentenceTransformer
            self._m = SentenceTransformer("BAAI/bge-m3")
            self.dense = self._m.encode([c.text for c in clauses], normalize_embeddings=True)
            self.mode = "BM25 + 임베딩(BGE-M3)"
        except Exception:
            from sklearn.feature_extraction.text import TfidfVectorizer
            self._v = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
            self._X = self._v.fit_transform([c.text.lower() for c in clauses])

    def search(self, query: str, k: int = 5) -> list[Clause]:
        bm = self.bm25.get_scores(tokenize(query))
        if self.dense is not None:
            qv = self._m.encode([query], normalize_embeddings=True)[0]
            dn = self.dense @ qv
        else:
            dn = (self._X @ self._v.transform([query.lower()]).T).toarray().ravel()
        rank = {}
        for scores in (bm, dn):              # RRF: 두 검색의 순위를 1/(60+순위)로 더한다
            for r, i in enumerate(sorted(range(len(scores)), key=lambda i: -scores[i])):
                rank[i] = rank.get(i, 0) + 1 / (60 + r + 1)
        return [self.clauses[i] for i in sorted(rank, key=lambda i: -rank[i])[:k]]
