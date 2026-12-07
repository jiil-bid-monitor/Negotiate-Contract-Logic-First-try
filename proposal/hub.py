"""오케스트레이션 허브 — 5단계를 차례로 부르고, 단계마다 어떤 제공자(규칙 / AI 서비스)를 쓸지 정한다.

제공자 = (단계 키, 이름) → 함수(ws, 앞 단계 결과들) → 결과 dict. 규칙 제공자 '규칙'은 늘 있음.
AI 서비스는 `register(단계, 이름, 함수)`로 붙이고 config/proposal_hub.json에서 단계별로 고름:
    {"concept": "규칙", "space": "규칙"}
고른 제공자가 등록돼 있지 않거나 실패하면 그 단계 결과에 status '실패'·이유를 남기고 다음 단계로(편집 단계가 빈 자리를 그대로 둠).
"""

from __future__ import annotations

import json
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .model import Workspace

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "proposal_hub.json"
RULE = "규칙"


@dataclass(frozen=True)
class Stage:
    no: int
    key: str
    name: str


STAGES = [Stage(1, "research", "조사"), Stage(2, "analysis", "분석"), Stage(3, "concept", "기획"),
          Stage(4, "space", "공간디자인"), Stage(5, "deck", "제안서 편집")]
_PROVIDERS: dict[tuple[str, str], Callable[[Workspace, dict], dict]] = {}


def register(stage_key: str, name: str, fn: Callable[[Workspace, dict], dict]) -> None:
    _PROVIDERS[(stage_key, name)] = fn


def providers(stage_key: str) -> list[str]:
    return [n for (k, n) in _PROVIDERS if k == stage_key]


def choice() -> dict[str, str]:
    if CONFIG.exists():
        try:
            return {k: str(v) for k, v in json.loads(CONFIG.read_text(encoding="utf-8")).items() if not k.startswith("_")}
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def _load_builtin() -> None:
    from .stages import analysis, concept, deck, research, space  # noqa: F401 — 각 모듈이 '규칙' 제공자를 등록


def run(ws: Workspace, start: int = 1, stop: int = 5, force: bool = False, log=print) -> dict[str, dict]:
    """start~stop 단계를 차례로. 이미 결과가 있는 단계는 force가 아니면 다시 안 돌림(앞 단계를 고쳐 다시 돌릴 때 --from N)."""
    _load_builtin()
    picked = choice()
    results: dict[str, dict] = {}
    for st in STAGES:
        old = ws.load(st.key, st.no)
        if st.no < start or st.no > stop:
            if old is not None:
                results[st.key] = old
            continue
        if old is not None and not force and old.get("status") == "완료":
            results[st.key] = old
            log(f"[{st.no} {st.name}] 이미 있음 — 건너뜀")
            continue
        name = picked.get(st.key, RULE)
        fn = _PROVIDERS.get((st.key, name))
        t0 = time.time()
        if fn is None:
            out = {"status": "실패", "reason": f"제공자 '{name}' 없음 (있는 것: {', '.join(providers(st.key)) or '없음'})"}
        else:
            try:
                out = fn(ws, results)
                out.setdefault("status", "완료")
            except Exception as err:  # noqa: BLE001 — 한 단계가 실패해도 다음 단계는 빈 자리로
                out = {"status": "실패", "reason": f"{type(err).__name__}: {err}"[:500],
                       "trace": traceback.format_exc()[-2000:]}
        out["provider"] = name
        out["seconds"] = round(time.time() - t0, 1)
        ws.save(st.key, st.no, out)
        results[st.key] = out
        log(f"[{st.no} {st.name}] {out['status']} ({name}, {out['seconds']}초)"
            + (f" — {out.get('reason')}" if out.get("reason") else ""))
    return results
