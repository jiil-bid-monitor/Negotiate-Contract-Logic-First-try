"""시험이 저장소 data/ 폴더의 회사 서류 기록(신청 상태·'추가 필요')을 건드리지 않게 임시 폴더로."""
import pytest


@pytest.fixture(autouse=True)
def _doc_state_files(tmp_path, monkeypatch):
    from nego import extsites
    from webapp import docexpiry

    monkeypatch.setattr(docexpiry, "APPLY_PATH", tmp_path / "doc_applying.json")
    monkeypatch.setattr(extsites, "KEPCO_GAP", 0.0)  # 한전 요청 간격(3초)은 시험에선 안 기다림
