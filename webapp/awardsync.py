"""낙찰 후 서류 폴더를 NAS ↔ 사내 공유 폴더로 맞추기(서버 PC, 2026-11-17 사용자 결정).

NAS 웹앱 컨테이너는 jiil-webapp 공유 폴더만 볼 수 있어 사내 공유 폴더에 직접 못 쓴다 → 두 공유 폴더를 다 여는 서버 PC가
1분마다 맞춘다. 담당자는 사내 공유 폴더 쪽 파일을 고치고(기준), 웹앱 '서류 현황'은 NAS 쪽을 읽으므로 고친 내용이 1분 안에 반영된다.
규칙: 한쪽에만 있는 파일은 다른 쪽으로 복사, 둘 다 있으면 수정 시각이 늦은 쪽이 이김(copy2로 시각을 같이 옮겨 되풀이 안 함), 지우지 않음.
사업 폴더(11/25 사용자): .env POSTAWARD_PROJECT_ROOT(사내 공유 '002 진행프로젝트')가 있으면 적격심사 서류를 만든 공고부터(폴더에 0_적격심사나 1_계약 —
11/30 사용자: NAS 웹앱 폴더는 개발자만 열 수 있음, 예전엔 1_계약부터) '입찰/번호_공고명'과 맞춤(끝나서 'YYYY 프로젝트/실행완료'로 옮긴 것은 그곳).
탈락한 공고 폴더는 NAS 웹앱이 탈락으로 옮기고(postaward.archive_lost) 여기서 사업 폴더 사본도 '입찰/_탈락'으로 옮김(drop_lost_projects, 그리다는
'[진행중]…/_탈락'). NAS의 탈락 폴더는 30일 뒤 지움(postaward.purge_lost, 11/25 사용자), 사업 폴더의 '_탈락'은 안 지움.
그리다(11/26): NAS '낙찰후서류/그리다' → 그리다 서버 폴더(GRIDA_PROJECT_ROOT, .env POSTAWARD_GRIDA_PROJECT_ROOT로 바꿈)의 '[진행중]_연도_공사진행_그리다'(끝난 사업은 '[진행완료]'), 지일 사업 폴더를 맞출 때 같이.
켜기: 서버 PC .env의 POSTAWARD_SHARE_DIR(사내 공유 폴더 쪽 '낙찰후서류' 위치). NAS 쪽은 POSTAWARD_NAS_DIR(기본 \\\\jiilserver\\jiil-webapp\\낙찰후서류).
shortcut: 1분마다 전체 비교 — 공고 폴더가 수백 개로 늘어 느려지면 바뀐 폴더만 보게 바꿀 것. 리빌드로 NAS가 사내 공유 폴더를 직접 보게 되면 이 동기화는 끔.
"""
from __future__ import annotations

import glob
import logging
import os
import shutil
import threading
from pathlib import Path

NAS_DIR = Path(r"\\jiilserver\jiil-webapp\낙찰후서류")
# 그리다 사업 폴더(2026-11-26 사용자 — 사내 공유의 그리다 서버 폴더): 진행 중은 '[진행중]_<연도>_공사진행_그리다', 끝난 사업은 '[진행완료]'
GRIDA_PROJECT_ROOT = Path(r"\\jiilserver\007 그리다\04_그리다")
GRIDA = "그리다"  # NAS 낙찰후서류 안 그리다 폴더(webapp App.award_root)
GROUPS = ("공사", "물품·용역")  # postaward.GROUPS의 폴더 이름(표준틀 폴더 _표준틀은 안 맞춤)
LOST_DIR = "탈락"
BID_DIR = "입찰"
PROJECT_LOST_DIR = "_탈락"  # 사업 폴더 쪽 탈락 — '입찰\_탈락'(11/30 사용자)
SLACK = 2.0  # 초 — 공유 폴더마다 시각 정밀도가 달라 이만큼은 같은 시각으로 봄
MARK = ".awardsync"  # NAS 공고 폴더 안 '사업 폴더와 맞춘 적 있음' 표시(점으로 시작해 맞추기·zip엔 안 들어감)


def _skip(p: Path) -> bool:
    return p.name.startswith(("~$", ".")) or p.name in ("Thumbs.db", "desktop.ini")


def sync_once(nas: Path, share: Path) -> dict:
    """한 번 맞춤 → {'to_share': n, 'to_nas': m, 'errors': k}."""
    done = {"to_share": 0, "to_nas": 0, "errors": 0}
    drop_lost(nas, share)
    for group in GROUPS:
        _sync_dir(nas / group, share / group, done)
    return done


def _sync_dir(a_root: Path, b_root: Path, done: dict, prefer_b: bool = False) -> int:
    """`prefer_b`면 둘 다 있는 파일은 시각과 상관없이 b(사내 공유) 쪽 — NAS 폴더를 새로 만든 첫 맞춤(sync_projects).
    돌려주는 값 = NAS 쪽으로 못 옮긴(또는 시각을 못 읽은) 파일 수."""
    rels, failed = set(), 0
    for root in (a_root, b_root):
        if root.is_dir():
            rels |= {p.relative_to(root) for p in root.rglob("*") if p.is_file() and not _skip(p)}
    for rel in sorted(rels):
        a, b = a_root / rel, b_root / rel
        key = ""
        try:
            if a.exists() and b.exists():
                ta, tb = a.stat().st_mtime, b.stat().st_mtime
                if abs(ta - tb) <= SLACK:
                    continue
                src, dst, key = (b, a, "to_nas") if tb > ta or prefer_b else (a, b, "to_share")
            else:
                src, dst, key = (a, b, "to_share") if a.exists() else (b, a, "to_nas")
            if key == "to_nas" and not a_root.is_dir():  # 맞추는 도중 NAS가 폴더를 탈락으로 옮김 — 되살리지 않음(11/30 교차 검증)
                return failed + 1
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            done[key] += 1
        except OSError as err:  # 엑셀에서 열려 있는 파일 등 — 다음 차례에 다시
            done["errors"] += 1
            failed += key != "to_share"
            logging.debug("낙찰후서류 맞추기 건너뜀 %s: %s", rel, err)
    return failed


def free_path(p: Path) -> Path:
    """같은 이름이 있으면 _2, _3 … 을 붙임(덮어쓰지 않게)."""
    n, q = 2, p
    while q.exists():
        q, n = p.with_name(f"{p.name}_{n}"), n + 1
    return q


def drop_lost(nas: Path, share: Path) -> None:
    """NAS에서 탈락으로 옮긴 공고 폴더가 사내 공유 쪽에 남아 있으면 거기서도 탈락으로(안 옮기면 다음 맞춤 때 되살아남)."""
    lost = nas / LOST_DIR
    for f in lost.iterdir() if lost.is_dir() else ():
        for group in GROUPS:
            if f.is_dir() and (share / group / f.name).is_dir() and not (nas / group / f.name).exists():
                try:
                    (share / LOST_DIR).mkdir(parents=True, exist_ok=True)
                    (share / group / f.name).rename(free_path(share / LOST_DIR / f.name))  # 열린 파일이 있으면 통째로 실패(사본 안 생김)
                except OSError as err:  # 엑셀에서 열려 있음 — 다음 차례에
                    logging.debug("탈락 폴더 옮기기 건너뜀 %s: %s", f.name, err)


def project_target(project_root: Path, name: str) -> Path:
    """계약까지 온 공고의 사업 폴더 — 진행 중은 연도와 상관없이 '입찰' 한 곳(11/25 사용자: 해를 넘겨도 예전 연도를 찾아가지 않게).
    담당자가 'YYYY 프로젝트/실행완료'로 옮긴 사업은 그곳."""
    for found in sorted(project_root.glob(f"20?? 프로젝트/실행완료/{glob.escape(name)}"), reverse=True):
        return found
    return project_root / BID_DIR / name


def grida_target(project_root: Path, name: str) -> Path:
    """그리다 사업 폴더 — 담당자가 '[진행완료]'로 옮긴 사업은 그곳, 아니면 가장 최근 연도 '[진행중]_<연도>_공사진행_그리다'(없으면 올해 이름으로)."""
    done = project_root / "[진행완료]" / name
    if done.is_dir():
        return done
    from datetime import date

    active = sorted(project_root.glob("[[]진행중[]]_20??_공사진행_그리다"))
    for d in reversed(active):  # 해가 바뀌어도 이미 있는 사업은 그 폴더 그대로 — 새 연도 폴더에 사본이 생기지 않게
        if (d / name).is_dir():
            return d / name
    return (active[-1] if active else project_root / f"[진행중]_{date.today().year}_공사진행_그리다") / name


def in_project(folder: Path) -> bool:
    """사업 폴더에 맞출 공고 — 적격심사 서류(0_적격심사)부터(11/30 사용자: NAS 웹앱 폴더는 개발자만 열 수 있어서). 예전엔 1_계약부터."""
    return (folder / "1_계약").is_dir() or (folder / "0_적격심사").is_dir()


def sync_projects(nas: Path, project_root: Path, target=project_target) -> dict:
    """적격심사 서류를 만든 공고 폴더 ↔ 사업 폴더."""
    done = {"to_share": 0, "to_nas": 0, "errors": 0}
    for group in GROUPS:
        for f in (nas / group).iterdir() if (nas / group).is_dir() else ():
            if in_project(f):
                t = target(project_root, f.name)
                back = t.parent / PROJECT_LOST_DIR / t.name
                if not t.exists() and back.is_dir():  # 탈락했다가 되살아난 공고 — 담당자가 고친 사본을 제자리로(11/30 교차 검증)
                    try:
                        back.rename(t)
                    except OSError as err:
                        logging.debug("탈락 사본 되돌리기 건너뜀 %s: %s", back, err)
                        continue
                # NAS 폴더를 새로 만들었으면('서류 다시 만들기' 등) 막 복사한 표준틀이 더 늦은 시각이라 담당자가 고친 사업 폴더 파일을 덮었음
                # → 표시(MARK)가 없는 NAS 폴더의 첫 맞춤은 사업 폴더 쪽이 이김, NAS 쪽으로 못 옮긴 파일 없이 끝나야 표시를 남김(11/30 교차 검증 —
                # 사업 폴더 쪽 엑셀이 열려 있어 그쪽으로 못 쓴 것은 상관없음: 그것까지 기다리면 그동안 웹앱이 NAS에 쓴 값이 계속 되돌려짐)
                first = not (f / MARK).exists()
                failed = _sync_dir(f, t, done, prefer_b=first)
                if first and not failed and f.is_dir():
                    try:
                        (f / MARK).touch()
                    except OSError as err:
                        logging.debug("맞춤 표시 남기기 건너뜀 %s: %s", f, err)
    return done


def drop_lost_projects(nas: Path, project_root: Path, target=project_target) -> int:
    """NAS에서 탈락으로 옮긴 공고(postaward.archive_lost)의 사업 폴더 사본을 그 옆 '_탈락'으로(11/30 사용자 — 지일 '입찰\\_탈락',
    그리다 '[진행중]_연도_공사진행_그리다\\_탈락'). 담당자가 '실행완료'·'[진행완료]'로 옮긴 사업은 안 건드림. 옮긴 수."""
    moved, lost = 0, nas / LOST_DIR
    for f in lost.iterdir() if lost.is_dir() else ():
        if not f.is_dir() or any((nas / group / f.name).exists() for group in GROUPS):
            continue
        t = target(project_root, f.name)
        if not t.is_dir() or not (t.parent.name == BID_DIR or t.parent.name.startswith("[진행중]")):
            continue
        try:
            (t.parent / PROJECT_LOST_DIR).mkdir(exist_ok=True)
            t.rename(free_path(t.parent / PROJECT_LOST_DIR / t.name))  # shutil.move는 열린 파일이 있으면 사본만 쌓였음(11/30 교차 검증)
            moved += 1
        except OSError as err:  # 엑셀에서 열려 있음 — 다음 차례에
            logging.debug("사업 폴더 탈락 옮기기 건너뜀 %s: %s", t, err)
    return moved


class AwardShareSync(threading.Thread):
    def __init__(self, nas: Path, share: Path | None, every: int = 60, project: Path | None = None,
                 grida: Path | None = None):
        super().__init__(daemon=True, name="award-share-sync")
        self.nas, self.share, self.every, self.project, self.grida = nas, share, every, project, grida
        self.stop = threading.Event()

    @classmethod
    def from_env(cls) -> "AwardShareSync | None":
        share = os.environ.get("POSTAWARD_SHARE_DIR", "").strip()
        project = os.environ.get("POSTAWARD_PROJECT_ROOT", "").strip()
        if not share and not project:
            return None
        grida = os.environ.get("POSTAWARD_GRIDA_PROJECT_ROOT", "").strip()
        return cls(Path(os.environ.get("POSTAWARD_NAS_DIR", "").strip() or NAS_DIR), Path(share) if share else None,
                   project=Path(project) if project else None,
                   grida=Path(grida) if grida else (GRIDA_PROJECT_ROOT if project else None))

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                self._once()
            except Exception:  # noqa: BLE001 — 공유 폴더가 잠깐 끊겨도(WinError 64 등) 다음 차례에 다시
                logging.exception("낙찰후서류 맞추기 실패 — 1분 뒤 다시")
            self.stop.wait(self.every)

    def _once(self) -> None:
        if not self.nas.is_dir():
            return
        d = {"to_share": 0, "to_nas": 0, "errors": 0}
        if self.project is not None:  # 사업 폴더를 쓰면 예전 시험 폴더(POSTAWARD_SHARE_DIR)는 안 맞춤
            if self.project.is_dir():
                drop_lost_projects(self.nas, self.project)
                d = sync_projects(self.nas, self.project)
            if self.grida is not None and self.grida.is_dir():  # 그리다는 그리다 서버 폴더로
                drop_lost_projects(self.nas / GRIDA, self.grida, grida_target)
                g = sync_projects(self.nas / GRIDA, self.grida, grida_target)
                d = {k: d[k] + g[k] for k in d}
        else:
            self.share.mkdir(parents=True, exist_ok=True)
            d = sync_once(self.nas, self.share)
        if d["to_share"] or d["to_nas"]:
            logging.info("낙찰후서류 맞춤: 사내 공유로 %d · NAS로 %d · 건너뜀 %d", d["to_share"], d["to_nas"], d["errors"])

def selfcheck() -> None:
    import tempfile
    import time

    with tempfile.TemporaryDirectory() as d:
        nas, share = Path(d) / "nas", Path(d) / "share"
        (nas / "공사" / "R1_A" / "0_적격심사").mkdir(parents=True)
        (nas / "공사" / "R1_A" / "0_적격심사" / "적격심사서류.xlsx").write_text("v1", encoding="utf-8")
        (nas / "_표준틀").mkdir()
        (nas / "_표준틀" / "t.xlsx").write_text("t", encoding="utf-8")
        assert sync_once(nas, share)["to_share"] == 1
        f_share = share / "공사" / "R1_A" / "0_적격심사" / "적격심사서류.xlsx"
        assert f_share.read_text(encoding="utf-8") == "v1" and not (share / "_표준틀").exists()
        assert sync_once(nas, share) == {"to_share": 0, "to_nas": 0, "errors": 0}  # 시각이 같아 되풀이 안 함
        f_share.write_text("담당자가 채움", encoding="utf-8")
        t = time.time() + 10
        os.utime(f_share, (t, t))
        assert sync_once(nas, share)["to_nas"] == 1  # 사내 공유 쪽에서 고친 것이 NAS로
        assert (nas / "공사" / "R1_A" / "0_적격심사" / "적격심사서류.xlsx").read_text(encoding="utf-8") == "담당자가 채움"
        (share / "공사" / "R1_A" / "~$적격심사서류.xlsx").write_text("lock", encoding="utf-8")
        assert sync_once(nas, share)["to_nas"] == 0  # 엑셀 임시 파일은 안 옮김
        (nas / "공사" / "R1_A" / "2_착공").mkdir()
        (nas / "공사" / "R1_A" / "2_착공" / "착공서류.xlsx").write_text("new", encoding="utf-8")
        assert sync_once(nas, share)["to_share"] == 1  # 낙찰 뒤 웹앱이 더한 파일도 사내 공유로
        # 탈락: NAS에서 탈락으로 옮기면 사내 공유 쪽도 옮기고 되살리지 않음
        (nas / LOST_DIR).mkdir()
        shutil.move(str(nas / "공사" / "R1_A"), str(nas / LOST_DIR / "R1_A"))
        assert sync_once(nas, share)["to_nas"] == 0
        assert not (nas / "공사" / "R1_A").exists() and not (share / "공사" / "R1_A").exists() and (share / LOST_DIR / "R1_A").is_dir()
        # 사업 폴더: 계약까지 온 공고만, 'YYYY 프로젝트'가 있을 때만
        root, r2 = Path(d) / "002", nas / "공사" / "R2_B"
        (r2 / "0_적격심사").mkdir(parents=True)
        (r2 / "0_적격심사" / "q.xlsx").write_text("q", encoding="utf-8")
        assert sync_projects(nas, root)["to_share"] == 1  # 적격심사 단계부터(11/30)
        bid = root / BID_DIR / "R2_B"
        assert (bid / "0_적격심사" / "q.xlsx").is_file()
        (r2 / "1_계약").mkdir()
        (r2 / "1_계약" / "c.xlsx").write_text("c", encoding="utf-8")
        assert sync_projects(nas, root)["to_share"] == 1 and (bid / "1_계약" / "c.xlsx").is_file()
        # 적격심사에서 떨어짐: NAS가 탈락으로 옮기면 사업 폴더 사본은 '입찰/_탈락'으로, 다시 안 생김
        r5 = nas / "물품·용역" / "R5_E"
        (r5 / "0_적격심사").mkdir(parents=True)
        (r5 / "0_적격심사" / "q.xlsx").write_text("q", encoding="utf-8")
        assert sync_projects(nas, root)["to_share"] == 1 and (root / BID_DIR / "R5_E").is_dir()
        shutil.move(str(r5), str(nas / LOST_DIR / "R5_E"))
        assert drop_lost_projects(nas, root) == 1 and drop_lost_projects(nas, root) == 0
        assert not (root / BID_DIR / "R5_E").exists() and (root / BID_DIR / PROJECT_LOST_DIR / "R5_E" / "0_적격심사" / "q.xlsx").is_file()
        assert sync_projects(nas, root)["to_share"] == 0 and not (root / BID_DIR / "R5_E").exists()
        # NAS 폴더가 없으면(맞추는 도중 탈락으로 옮김) 공유 폴더 쪽 파일로 되살리지 않음
        ghost, done = nas / "물품·용역" / "R5_E", {"to_share": 0, "to_nas": 0, "errors": 0}
        _sync_dir(ghost, root / BID_DIR / PROJECT_LOST_DIR / "R5_E", done)
        assert not ghost.exists() and done["to_nas"] == 0
        # 탈락했다가 되살아남(판정이 뒤집혀 낙찰): '_탈락'의 사본(담당자가 고친 것 포함)을 제자리로
        (root / BID_DIR / PROJECT_LOST_DIR / "R5_E" / "담당.txt").write_text("담당자", encoding="utf-8")
        shutil.move(str(nas / LOST_DIR / "R5_E"), str(r5))
        assert sync_projects(nas, root)["to_nas"] == 1 and (r5 / "담당.txt").is_file()
        assert (root / BID_DIR / "R5_E" / "담당.txt").is_file() and not (root / BID_DIR / PROJECT_LOST_DIR / "R5_E").exists()
        (bid / "2.txt").write_text("담당자", encoding="utf-8")
        assert sync_projects(nas, root)["to_nas"] == 1 and (r2 / "2.txt").is_file()
        moved = root / "2027 프로젝트" / "실행완료" / "R2_B"  # 끝나서 담당자가 옮김 — 따라가고 '입찰'에 되살리지 않음
        moved.parent.mkdir(parents=True)
        bid.rename(moved)
        (r2 / "3.txt").write_text("웹앱", encoding="utf-8")
        assert sync_projects(nas, root)["to_share"] == 1 and (moved / "3.txt").is_file() and not bid.exists()
        # NAS 폴더를 지우고 다시 만듦('서류 다시 만들기'): 막 복사한 틀(늦은 시각)이 담당자가 고친 사업 폴더 파일을 덮지 않음
        r7 = nas / "공사" / "R7_G"
        (r7 / "1_계약").mkdir(parents=True)
        (r7 / "1_계약" / "c.xlsx").write_text("틀", encoding="utf-8")
        assert sync_projects(nas, root)["to_share"] == 1 and (r7 / MARK).is_file()
        p7 = root / BID_DIR / "R7_G" / "1_계약" / "c.xlsx"
        p7.write_text("담당자가 채움", encoding="utf-8")
        old = time.time() - 600  # 담당자가 고친 지 10분
        os.utime(p7, (old, old))
        shutil.rmtree(r7)
        (r7 / "1_계약").mkdir(parents=True)
        (r7 / "1_계약" / "c.xlsx").write_text("틀", encoding="utf-8")  # 지금 시각
        assert sync_projects(nas, root)["to_nas"] == 1, "새로 만든 NAS 폴더의 첫 맞춤은 사업 폴더 쪽"
        assert p7.read_text(encoding="utf-8") == "담당자가 채움" == (r7 / "1_계약" / "c.xlsx").read_text(encoding="utf-8")
        (r7 / "1_계약" / "c.xlsx").write_text("웹앱", encoding="utf-8")
        t = time.time() + 10
        os.utime(r7 / "1_계약" / "c.xlsx", (t, t))
        assert sync_projects(nas, root)["to_share"] == 1 and p7.read_text(encoding="utf-8") == "웹앱"  # 그다음부터는 늦게 고친 쪽
        # 그리다: NAS 낙찰후서류/그리다 → 그리다 서버 폴더의 가장 최근 '[진행중]_연도_공사진행_그리다', 끝난 사업은 '[진행완료]'
        groot, g = Path(d) / "04_그리다", nas / GRIDA / "물품·용역" / "R3_C"
        (g / "1_계약").mkdir(parents=True)
        (g / "1_계약" / "c.xlsx").write_text("c", encoding="utf-8")
        for year in ("2025", "2026"):
            (groot / f"[진행중]_{year}_공사진행_그리다").mkdir(parents=True)
        assert sync_projects(nas / GRIDA, groot, grida_target)["to_share"] == 1
        assert (groot / "[진행중]_2026_공사진행_그리다" / "R3_C" / "1_계약" / "c.xlsx").is_file()
        assert not (root / BID_DIR / "R3_C").exists() and sync_projects(nas, root)["to_share"] == 0, "그리다는 지일 '입찰'로 안 감"
        (groot / "[진행완료]").mkdir()
        (groot / "[진행중]_2026_공사진행_그리다" / "R3_C").rename(groot / "[진행완료]" / "R3_C")
        (g / "4.txt").write_text("웹앱", encoding="utf-8")
        assert sync_projects(nas / GRIDA, groot, grida_target)["to_share"] == 1 and (groot / "[진행완료]" / "R3_C" / "4.txt").is_file()
        (groot / "[진행중]_2025_공사진행_그리다" / "R4_D").mkdir()  # 예전 연도 폴더에 있던 사업 — 새 연도로 옮겨 가지 않음
        assert grida_target(groot, "R4_D") == groot / "[진행중]_2025_공사진행_그리다" / "R4_D"
        # 그리다 적격심사 단계·탈락: '[진행중]…/_탈락'으로, '[진행완료]'의 사업은 그대로
        g6 = nas / GRIDA / "공사" / "R6_F"
        (g6 / "0_적격심사").mkdir(parents=True)
        (g6 / "0_적격심사" / "q.xlsx").write_text("q", encoding="utf-8")
        assert sync_projects(nas / GRIDA, groot, grida_target)["to_share"] == 1
        (nas / GRIDA / LOST_DIR).mkdir()
        shutil.move(str(g6), str(nas / GRIDA / LOST_DIR / "R6_F"))
        shutil.move(str(g), str(nas / GRIDA / LOST_DIR / "R3_C"))
        assert drop_lost_projects(nas / GRIDA, groot, grida_target) == 1
        assert (groot / "[진행중]_2026_공사진행_그리다" / PROJECT_LOST_DIR / "R6_F").is_dir() and (groot / "[진행완료]" / "R3_C").is_dir()
    print("ok")


if __name__ == "__main__":
    selfcheck()
