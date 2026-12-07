"""공고 첨부 받기·읽기 — 정량평가서(quantdocs)와 같은 코드를 씀."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .model import Workspace

READABLE = {".pdf", ".hwp", ".hwpx", ".txt"}


def fetch(ws: Workspace, notice_no: str) -> None:
    """나라장터에서 공고 정보·첨부를 작업 폴더 '첨부/'로."""
    from quantdocs import g2b

    nf = g2b.fetch_notice(notice_no, ws.files_dir, licenses=False)
    if not nf.title:
        raise SystemExit(f"공고를 찾지 못했습니다: {notice_no}")
    ws.meta.update({"no": nf.no, "ord": nf.ord, "title": nf.title, "institution": nf.institution,
                    "work_type": nf.work_type, "award_method": nf.award_method, "posted": nf.posted,
                    "budget": nf.budget, "skipped": nf.skipped})
    ws.save_meta()


def copy_in(ws: Workspace, folder: Path) -> None:
    """이미 받아 둔 첨부 폴더를 작업 폴더로 복사."""
    ws.files_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(Path(folder).iterdir()):
        if p.is_file():
            shutil.copy2(p, ws.files_dir / p.name)
    ws.meta.setdefault("title", Path(folder).name)
    ws.save_meta()


def _rank(name: str) -> int:
    """제안요청서 → 과업지시서 → 공고문 → 그 밖 순으로 읽음."""
    n = re.sub(r"\s+", "", name)
    for i, w in enumerate(("제안요청", "과업지시|과업내용", "공고")):
        if re.search(w, n):
            return i
    return 3


def read_texts(ws: Workspace) -> dict[str, str]:
    """{파일 이름: 글} — 읽을 수 있는 첨부만, 읽는 순서대로."""
    files = sorted((p for p in ws.files_dir.glob("*") if p.suffix.lower() in READABLE), key=lambda p: (_rank(p.name), p.name))
    out: dict[str, str] = {}
    for p in files:
        if p.suffix.lower() == ".txt":
            out[p.name] = p.read_text(encoding="utf-8", errors="replace")
            continue
        from quantdocs import notice

        try:
            out[p.name] = notice.doc_text(p)
        except Exception as err:  # noqa: BLE001
            out[p.name] = ""
            ws.meta.setdefault("unread", []).append(f"{p.name}: {type(err).__name__}")
    return out
