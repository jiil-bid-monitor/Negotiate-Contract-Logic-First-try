"""단계 사이에 주고받는 결과 — 작업 폴더의 JSON 파일 하나씩(stage1_research.json …)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Fact:
    """원문에서 읽은 값 하나 — 값·근거 문장·출처 파일. 못 찾으면 value가 빈 글자."""
    value: str = ""
    quote: str = ""
    source: str = ""

    def __bool__(self) -> bool:
        return bool(self.value)

    def as_dict(self) -> dict:
        return {"value": self.value, "quote": self.quote, "source": self.source}


@dataclass
class Workspace:
    """공고 하나의 작업 폴더."""
    root: Path
    meta: dict = field(default_factory=dict)

    @property
    def files_dir(self) -> Path:
        return self.root / "첨부"

    def stage_path(self, key: str, no: int) -> Path:
        return self.root / f"stage{no}_{key}.json"

    def save(self, key: str, no: int, data: dict) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        p = self.stage_path(key, no)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        return p

    def load(self, key: str, no: int) -> dict | None:
        p = self.stage_path(key, no)
        if not p.exists():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def save_meta(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "meta.json").write_text(json.dumps(self.meta, ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def open(cls, root: Path) -> "Workspace":
        root = Path(root)
        meta_p = root / "meta.json"
        meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
        return cls(root, meta)
