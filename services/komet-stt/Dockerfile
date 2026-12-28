# komet-stt: local speech-to-text (faster-whisper on the processor) behind OpenAI's transcription route.
# Internal only. Built on the person's computer and never published or pushed (docs/SPEECH-INPUT-LICENCES.md): the PyAV
# package brings FFmpeg libraries with GPL parts into the image. Nothing of them is in KOMET's repository.
FROM python:3.12.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
# The model: OpenAI Whisper small.en converted for CTranslate2 by Systran (MIT). Four files of one pinned
# revision, each checked against its SHA-256 while the image is built. The running container fetches nothing.
ARG MODEL=https://huggingface.co/Systran/faster-whisper-small.en/resolve/d1d751a5f8271d482d14ca55d9e2deeebbae577f
ADD --chmod=644 --checksum=sha256:62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a ${MODEL}/model.bin /models/small.en/model.bin
ADD --chmod=644 --checksum=sha256:666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae ${MODEL}/config.json /models/small.en/config.json
ADD --chmod=644 --checksum=sha256:929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df ${MODEL}/tokenizer.json /models/small.en/tokenizer.json
ADD --chmod=644 --checksum=sha256:ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf ${MODEL}/vocabulary.txt /models/small.en/vocabulary.txt
# ADD gives the folders it makes the files' mode; a folder must be 755 to be entered by the service's account.
RUN chmod 755 /models /models/small.en
WORKDIR /srv
COPY services/komet-stt/requirements.txt services/komet-stt/requirements-engine.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-engine.txt
COPY services/komet-stt/app ./app
# Its own account: this service shares no folder with any other.
RUN useradd --uid 10004 --no-create-home komet-stt
USER 10004
EXPOSE 8713
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import json,urllib.request;assert json.load(urllib.request.urlopen('http://127.0.0.1:8713/health'))['ok']"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8713", "--no-access-log"]
