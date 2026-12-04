"""2026-12-04 제보 — hwpx '<hp:t><hp:fwSpace/>  가. </hp:t>'의 '가.'가 빠져 참가자격 첫 항목을 못 잡았음."""
import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nego.attachments import extract_text  # noqa: E402
from nego.qualification_text import find_qualification_section  # noqa: E402

NS = 'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'


def _hwpx(paras: list[str]) -> bytes:
    body = "".join(f"<hp:p><hp:run>{p}</hp:run></hp:p>" for p in paras)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Contents/section0.xml", f'<hs:sec {NS}>{body}</hs:sec>')
    return buf.getvalue()


def test_text_after_inline_space_kept():
    data = _hwpx(["<hp:t>4. 참가 자격</hp:t>",
                  "<hp:t><hp:fwSpace/>  가. </hp:t><hp:t>건설엔지니어링업(종합)[업종코드:4966]을 등록한 업체</hp:t>",
                  "<hp:t>   나. 측량업<hp:tab/>등록 업체</hp:t>"])
    t = extract_text(data, "a.hwpx")
    assert "  가. 건설엔지니어링업(종합)" in t and "측량업 등록" in t
    sec = find_qualification_section(t)
    assert sec and sec.items[0].startswith("가.")
