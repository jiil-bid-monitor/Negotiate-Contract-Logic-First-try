"""예산서 스캔 쪽을 PaddleOCR(한국어 PP-OCRv5, GPU)로 읽어 쪽마다 글 상자 JSON으로 남김 — 후보 뽑기(budget_projects.py)가 Tesseract 대신 씀(2026-12-04).

먼저 저장소 파이썬으로 OCR할 쪽 목록을 만듦:  py scripts/budget_projects.py "예산안 폴더" --list-scan   → 폴더 '_스캔본_쪽.json'
그다음 PaddleOCR 가상환경 파이썬으로(처음 한 번: ~/pocr_gpu/Scripts/python.exe -m pip install pypdfium2):
  DEVICE=gpu:0 ~/pocr_gpu/Scripts/python.exe scripts/paddle_budget_ocr.py "예산안 폴더" [k n]
  k n: 여러 창으로 나눠 돌릴 때 이 창은 n개 중 k번째 쪽들만(0부터). 이미 읽은 쪽은 건너뜀 — 끊겨도 같은 명령을 다시.
결과: PDF 옆 '_OCR_paddle/{PDF 이름}/p0001.json'(쪽 번호 1부터, [{"t": 글, "s": 확신도, "b": [x1, y1, x2, y2]}]).
NAS _세연\\도구\\paddle_pages.py(그림 폴더용)와 같은 설정 — 여기선 PDF 쪽을 바로 그림으로 바꿔 읽음(그림 파일 안 남김).
"""
import json
import os
import pathlib
import sys
import time

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
DPI = 300
OUT_DIR = "_OCR_paddle"


def out_path(pdf: pathlib.Path, page: int) -> pathlib.Path:
    return pdf.parent / OUT_DIR / pdf.stem / f"p{page + 1:04d}.json"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    if not argv:
        print(__doc__)
        return 2
    root = pathlib.Path(argv[0])
    k, n = (int(argv[1]), int(argv[2])) if len(argv) > 2 else (0, 1)
    plan_file = root / "_스캔본_쪽.json"
    if not plan_file.exists():
        print(f"{plan_file}가 없습니다 — 먼저 budget_projects.py \"{root}\" --list-scan")
        return 1
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    jobs = [(root / rel, p) for rel, pages in plan.items() for p in pages]
    jobs = [j for j in jobs[k::n] if not out_path(*j).exists()]
    print(f"[{k}] 읽을 쪽 {len(jobs)}개", flush=True)
    if not jobs:
        return 0

    import numpy as np
    import pypdfium2 as pdfium
    from paddleocr import PaddleOCR

    ocr = PaddleOCR(lang="korean", use_doc_orientation_classify=False, use_doc_unwarping=False,
                    use_textline_orientation=False, cpu_threads=int(os.environ.get("THREADS", "6")),
                    device=os.environ.get("DEVICE", "cpu"))
    t0, done, doc, cur = time.time(), 0, None, None
    try:
        for pdf, page in jobs:
            if pdf != cur:
                if doc is not None:
                    doc.close()
                doc, cur = pdfium.PdfDocument(str(pdf)), pdf
            pg = doc[page]
            img = np.array(pg.render(scale=DPI / 72).to_pil().convert("RGB"))[:, :, ::-1].copy()  # BGR
            pg.close()
            r = ocr.predict(img)[0]
            boxes = [{"t": t, "s": round(float(s), 3), "b": [int(v) for v in b]}
                     for t, s, b in zip(r["rec_texts"], r["rec_scores"], r["rec_boxes"])]
            out = out_path(pdf, page)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps(boxes, ensure_ascii=False), encoding="utf-8")
            tmp.replace(out)
            done += 1
            if done % 20 == 0:
                left = (time.time() - t0) / done * (len(jobs) - done)
                print(f"[{k}] {done}/{len(jobs)}쪽 {time.time() - t0:.0f}초 (남은 시간 약 {left / 60:.0f}분) — {pdf.name}", flush=True)
    finally:
        if doc is not None:
            doc.close()
    print(f"[{k}] 끝 {done}쪽 {time.time() - t0:.0f}초", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
