# 워커 이미지 스모크 테스트 — 컨테이너 안에서 stdin 으로 실행된다(.github/actions/build-worker).
# 비밀값·AWS·Gemini 는 쓰지 않는다(분석 실행 없음).
import os, subprocess, tempfile, warnings
warnings.filterwarnings("ignore")
import mvp_ver_1_9_3                      # whisper·torch·faiss·cv2·genai import
import inspect, operator, risk_labels
# worker.py run_job 이 엔진을 부르는 모양: (위치 인자 수, 이름 인자). worker.py 와 같은지는 test_worker_smoke.py 가 본다
ENGINE_CALLS = {
    "mvp.CrisisConsultantSystem": (0, ("report_dir",)),
    "CopyrightRunner": (0, ("job_id",)),
    "analyze_only": (2, ("on_video_ready", "transcript_dir", "genre")),
    "finalize_reports": (3, ("include_copyright", "report_dir")),
}


def check_engine_calls(engine):
    """인자만 맞춰 본다(실행·과금 없음). 안 맞는 엔진이 승격되면 모든 작업이 TypeError 로 실패한다(N-079·C18)."""
    n, kw = ENGINE_CALLS["analyze_only"]
    no_genre = ("analyze_only", (n, [k for k in kw if k != "genre"]))   # 장르를 고르지 않은 작업은 이 인자를 넘기지 않는다
    for name, (n, kw) in [*ENGINE_CALLS.items(), no_genre]:
        try:
            inspect.signature(operator.attrgetter(name)(engine)).bind(*[None] * n, **dict.fromkeys(kw))
        except (AttributeError, TypeError) as e:
            raise AssertionError(f"엔진 {name} 이 워커 호출과 맞지 않음({e}) — ai-engine.ref 확인") from None
    runner = engine.CopyrightRunner(job_id="smoke")
    inspect.signature(runner.start).bind("video.mp4")
    assert runner.result() is None, "시작하지 않은 CopyrightRunner.result() 는 None 이어야 함"
    assert engine.mvp.CostTracker().summary()["est_usd"] == 0   # 워커가 jobs.llm_cost_usd 로 적는 칸


check_engine_calls(mvp_ver_1_9_3)
print("engine rules:", risk_labels.VERSION)
import torch, joblib
assert not torch.cuda.is_available()
print("torch", torch.__version__)
b = joblib.load("models/controversy_model.joblib")
print("classifier classes:", len(b["mlb"].classes_))

import pdf_from_md, fitz
d = tempfile.mkdtemp()
md = os.path.join(d, "t.md")
with open(md, "w", encoding="utf-8") as f:
    f.write("# 한글 테스트\n\n| 항목 | 값 |\n|---|---|\n| 위험도 | 🔴 높음 |\n\n```\ncode 코드\n```\n")
pdf = pdf_from_md.render(md, os.path.join(d, "t.pdf"))
assert pdf, "PDF 생성 실패"
doc = fitz.open(pdf)
fonts = {f[3] for p in doc for f in p.get_fonts()}
print("pdf fonts:", sorted(fonts))
assert any("Nanum" in f for f in fonts), fonts
assert "한글" in doc[0].get_text()

subprocess.run(["python", "-c", "import pipeline"], cwd="copyright_detector", check=True)  # 저작권 분석기 import
subprocess.run(["ffmpeg", "-version"], check=True, capture_output=True)
# 실제 이미지 경로: JPEG 인코딩·디코딩(Pillow·OpenCV) → EasyOCR → CLIP 전처리 → reportlab 이미지 PDF
import cv2, numpy as np, easyocr
from PIL import Image, ImageDraw, ImageFont, __version__ as pil_version
print("pillow", pil_version)
img = Image.new("RGB", (640, 200), "white")
font = ImageFont.truetype("/usr/share/fonts/truetype/nanum/NanumBarunGothicBold.ttf", 64)
ImageDraw.Draw(img).text((30, 60), "LAVCCA 2026", fill="black", font=font)
jpg = os.path.join(d, "sample.jpg")
img.save(jpg, quality=90)
with Image.open(jpg) as im:
    im.load()
    assert im.size == (640, 200) and im.mode == "RGB"
arr = cv2.imread(jpg)
assert arr is not None and arr.shape[:2] == (200, 640)
reader = easyocr.Reader(["ko", "en"], gpu=False, verbose=False)
text = " ".join(t for _, t, _ in reader.readtext(arr)).upper()
print("ocr:", text)
assert "LAVCCA" in text.replace(" ", ""), text

from transformers import CLIPProcessor
px = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")(images=Image.open(jpg), return_tensors="pt")["pixel_values"]
assert tuple(px.shape) == (1, 3, 224, 224), px.shape

from reportlab.pdfgen import canvas
rpdf = os.path.join(d, "img.pdf")
c = canvas.Canvas(rpdf); c.drawImage(jpg, 50, 600, width=320, height=100); c.save()
assert fitz.open(rpdf)[0].get_images(), "reportlab PDF 에 이미지 없음"

print("smoke ok")
