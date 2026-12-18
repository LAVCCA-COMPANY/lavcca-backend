# Lavcca(NATAM 엔진) 분석 워커 이미지 (위기 분석 + 저작권 감지기, 큰 이미지 1개). 빌드 컨텍스트 = apps/worker/
#
#   docker build -t lavcca-worker .
#   docker run --rm \
#     --env-file .env --env-file copyright_detector/.env \
#     -v "<영상 폴더>:/data/in:ro" -v "<결과 폴더>:/data/out" \
#     lavcca-worker --job-id test1 --input /data/in/video.mp4 --output-dir /data/out/test1
#
# 비밀값은 이미지에 넣지 않는다(.dockerignore). 실행 시 환경변수로 주입한다.
#   · docker --env-file 은 값의 따옴표를 벗기지 않는다. .env 값이 "..." 로 감싸져 있으면 따옴표를 빼고 쓸 것.
#   · Google Vision 키 파일은 따로 마운트: -v "<키 파일>:/secrets/gcp.json:ro" -e GOOGLE_APPLICATION_CREDENTIALS=/secrets/gcp.json
# 사례 인덱스(casedb/)는 이미지에 없다 → 유사 사례 검색은 꺼진 채로 돈다(인덱스 배포는 T3 이후).
# Whisper 모델은 넣지 않았다. Gemini 전사 실패 시 Whisper 폴백이 돌면 실행 중 내려받는다.

FROM python:3.11-slim-trixie

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    WHISPER_FALLBACK=0
# WHISPER_FALLBACK=0: Gemini 전사가 일시 장애로 실패하면 Whisper(모델 미포함, CPU 라 느림) 대신
#   worker.py 가 retry_later 로 끝낸다.

# ffmpeg: 오디오·프레임 추출 / fonts-nanum: 보고서 PDF 한글(없으면 PDF 생성 실패). OCR 은 EasyOCR(pip)
#   trixie 에는 fonts-nanum-coding 이 따로 없다(fonts-nanum 에 합쳐짐). 코드용 폰트가 없으면
#   pdf_from_md 가 본문 폰트로 대체한다.
# libssl3t64·openssl: 기반 이미지(3.5.9-1~deb13u1)를 trixie-security 수정판으로 올린다(DSA-6682-1, CVE 12건).
#   기반 이미지가 수정판을 담게 되면 --only-upgrade 는 아무것도 안 하고, 아래 버전 검사만 남는다.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        fonts-nanum \
        libglib2.0-0 libgomp1 \
    && apt-get install -y --no-install-recommends --only-upgrade libssl3t64 openssl \
    && for p in libssl3t64 openssl; do \
           v="$(dpkg-query -W -f='${Version}' "$p")"; echo "$p $v"; \
           dpkg --compare-versions "$v" ge 3.5.10-1~deb13u1 || { echo "$p $v < 3.5.10-1~deb13u1 (DSA-6682-1)"; exit 1; }; \
       done \
    && rm -rf /var/lib/apt/lists/* \
    && ls /usr/share/fonts/truetype/nanum \
    && test -f /usr/share/fonts/truetype/nanum/NanumBarunGothic.ttf \
    && test -f /usr/share/fonts/truetype/nanum/NanumBarunGothicBold.ttf

WORKDIR /app

# CPU 전용 torch 를 먼저 깐다 → requirements 의 torch==2.6.0 이 이미 만족돼 CUDA 휠(수 GB)을 받지 않는다
RUN pip install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt ./requirements.txt
COPY copyright_detector/requirements.txt ./copyright_detector/requirements.txt
# AI-07 7b-S: triton(약 1 GB)은 openai-whisper 가 linux x86_64 에서 끌어오지만 CUDA 커널(whisper 단어 시각 계산) 전용 —
#   CPU 이미지에서는 쓰이지 않는다(whisper 는 triton 이 없으면 그 경로를 건너뜀). 설치와 같은 단계에서 지워야 층에 남지 않는다
RUN pip install -r requirements.txt -r copyright_detector/requirements.txt \
 && pip uninstall -y triton && ! python -c "import triton" 2>/dev/null

RUN useradd --create-home app && chown app /app
USER app

# 실행 중 내려받던 모델을 빌드 때 받아 둔다(EasyOCR 한/영, 저작권 CLIP)
# AI-07 7b-S: CLIP 저장소 기본 리비전은 pytorch_model.bin 만 있고, transformers 가 변환 PR 리비전의 model.safetensors(약 0.6 GB)를
#   따로 받아 둘이 겹쳤다(use_safetensors=False 여도 받아짐). 실행 중(HF_HUB_OFFLINE)에는 .bin 만 쓰므로 같은 단계에서 safetensors
#   링크와 실제 파일을 지우고(층에 남지 않음) 오프라인 로드로 확인한다
RUN python -c "import easyocr; easyocr.Reader(['ko', 'en'], gpu=False, verbose=False)" \
 && python -c "from transformers import CLIPModel, CLIPProcessor; m = 'openai/clip-vit-base-patch32'; CLIPModel.from_pretrained(m); CLIPProcessor.from_pretrained(m)" \
 && for f in $(find /home/app/.cache/huggingface -name 'model.safetensors'); do rm -f "$(readlink -f "$f")" "$f"; done \
 && ! find /home/app/.cache/huggingface -name 'model.safetensors' | grep -q . \
 && HF_HUB_OFFLINE=1 python -c "from transformers import CLIPModel, CLIPProcessor; m = 'openai/clip-vit-base-patch32'; CLIPModel.from_pretrained(m); CLIPProcessor.from_pretrained(m)"
# 위에서 받은 모델만 쓴다: 실행 중 huggingface.co 확인 요청을 끈다(네트워크가 느리거나 막히면 CLIP 로드가 수 분 지연).
#   이미지에 없는 Hugging Face 모델을 새로 쓰면 실행 시 바로 실패한다 → 위 RUN 에 추가할 것.
ENV HF_HUB_OFFLINE=1

COPY --chown=app:app . .

ENTRYPOINT ["python", "worker.py"]
