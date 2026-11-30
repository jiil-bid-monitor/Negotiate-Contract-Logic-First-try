"""도우미 질문 기록(data/help_questions.json)과 같이 보낸 사진(data/help_images/) — 2026-11-30 사용자 요청.

사진은 화면이 줄여서(긴 쪽 1600px JPG) data URL로 보냄 → 여기서 그림 파일인지 보고 저장, 90일 지나면 지움.
회사 밖으로는 안 보냄(개발자 방 알림엔 글만). 서버 PC는 받은 것을 NAS로 넘겨 한 곳에 쌓음(server.py).
"""
from __future__ import annotations

import base64
import json
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

KEEP_ROWS = 2000
KEEP_DAYS = 90
MAX_IMAGE = 3_000_000  # 바이트 — 화면이 줄여 보내 보통 몇백 KB
IMAGE_DIR = "help_images"
NAME_RE = re.compile(r"^\d{8}_\d{6}_[0-9a-f]{6}\.(jpg|png)$")
_lock = threading.Lock()


def _decode(data_url: str) -> tuple[bytes, str]:
    """'data:image/jpeg;base64,…' → (바이트, 확장자). 그림이 아니거나 너무 크면 ValueError."""
    m = re.match(r"^data:image/(jpeg|png);base64,([A-Za-z0-9+/=\s]+)$", data_url or "")
    if not m:
        raise ValueError("사진은 JPG·PNG만 됩니다")
    raw = base64.b64decode(m.group(2))
    if len(raw) > MAX_IMAGE:
        raise ValueError("사진이 너무 큽니다")
    ext = "jpg" if raw[:3] == b"\xff\xd8\xff" else "png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else ""
    if not ext:
        raise ValueError("사진 파일이 아닙니다")
    return raw, ext


def _purge(folder: Path) -> None:
    cut = time.time() - KEEP_DAYS * 86400
    for f in folder.glob("*"):
        try:
            if f.is_file() and f.stat().st_mtime < cut:
                f.unlink()
        except OSError:
            pass


def save(data_dir: Path, item: dict) -> dict | None:
    """한 줄 남김 → 남긴 줄(글이 없으면 None). 사진(item['img'] = data URL)이 있으면 파일로 저장하고 줄엔 파일 이름."""
    q = str(item.get("q") or "").strip()[:300]
    img = item.get("img")
    if not q and not img:
        return None
    row = {"q": q or "(사진)", "result": str(item.get("result") or "")[:20], "tab": str(item.get("tab") or "")[:20],
           "hit": str(item.get("hit") or "")[:80],  # 어느 질문으로 알아들었는지(11/25) — 낱말·같은 뜻 표를 늘릴 때 봄
           "who": str(item.get("who") or "")[:20], "co": str(item.get("co") or "")[:10],  # 적은 사람·회사(11/27 사용자 — 쓰는 사람 파악)
           "at": datetime.now().isoformat(timespec="seconds")}
    if item.get("after"):  # 어느 오류 답을 읽은 뒤 적었는지(11/30)
        row["after"] = str(item["after"])[:80]
    with _lock:
        if img:
            raw, ext = _decode(str(img))
            folder = data_dir / IMAGE_DIR
            folder.mkdir(parents=True, exist_ok=True)
            _purge(folder)
            name = f"{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(3)}.{ext}"
            (folder / name).write_bytes(raw)
            row["img"] = name
        path = data_dir / "help_questions.json"
        rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        rows = (rows + [row])[-KEEP_ROWS:]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    return row


def load(data_dir: Path) -> list[dict]:
    path = data_dir / "help_questions.json"
    with _lock:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def image(data_dir: Path, name: str) -> tuple[bytes, str] | None:
    """저장한 사진 → (바이트, Content-Type). 이름이 이상하거나 없으면 None."""
    if not NAME_RE.match(name or ""):
        return None
    f = data_dir / IMAGE_DIR / name
    if not f.is_file():
        return None
    return f.read_bytes(), "image/jpeg" if name.endswith(".jpg") else "image/png"


def alert_text(row: dict) -> str:
    """개발자 방 한 줄 — 누가·어느 탭·무슨 글(사진은 안 보냄)."""
    who = row.get("who") or "이름 없음"
    co = "그리다" if row.get("co") == "grida" else "지일"
    head = f"[도우미] {who} · {co} · {row.get('tab') or '-'}"
    tail = (f"\n읽은 답: {row['after']}" if row.get("after") else "") + ("\n사진 있음 — 개발자 탭에서 보기" if row.get("img") else "")
    return f"{head}\n{row['q']}{tail}"


def alert(row: dict) -> None:
    """개발자 방(TELEGRAM_DEV_CHAT_ID)에 알림 — 뒤에서 보내 화면을 기다리게 하지 않음, 실패해도 기록은 그대로."""
    def run() -> None:
        try:
            from nego.telegram import send_dev_alert

            send_dev_alert(alert_text(row))
        except Exception:  # noqa: BLE001 — 알림 실패로 기록이 막히지 않게
            pass

    threading.Thread(target=run, daemon=True, name="help-alert").start()


def selfcheck() -> None:
    import tempfile

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        assert save(d, {"q": ""}) is None
        r = save(d, {"q": "폴더가 안 생겨요", "who": "가", "co": "jiil", "tab": "award", "after": "'폴더가 없습니다'라고 나옵니다",
                     "img": "data:image/png;base64," + base64.b64encode(png).decode()})
        assert r["img"].endswith(".png") and image(d, r["img"]) == (png, "image/png")
        assert "사진 있음" in alert_text(r) and "읽은 답" in alert_text(r) and alert_text(r).startswith("[도우미] 가 · 지일 · award")
        assert image(d, "../help_questions.json") is None and image(d, "x.png") is None
        for bad in ("data:image/gif;base64,R0lG", "data:image/png;base64," + base64.b64encode(b"<svg>").decode(), "javascript:1"):
            try:
                save(d, {"q": "x", "img": bad})
                raise AssertionError(bad)
            except ValueError:
                pass
        assert [x["q"] for x in load(d)] == ["폴더가 안 생겨요"]  # 잘못된 사진이면 줄도 안 남김
        old = d / IMAGE_DIR / "20000101_000000_aaaaaa.png"
        old.write_bytes(png)
        t = time.time() - (KEEP_DAYS + 1) * 86400
        import os

        os.utime(old, (t, t))
        save(d, {"q": "또", "img": "data:image/png;base64," + base64.b64encode(png).decode()})
        assert not old.exists() and len(load(d)) == 2  # 90일 지난 사진은 지움


if __name__ == "__main__":
    selfcheck()
    print("ok")
