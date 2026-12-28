"""komet-stt: local speech-to-text for the chat page's microphone button. Port 8713.

komet-core posts a recording to OpenAI's transcription route and gets the text back. Nothing is kept: no audio
and no text is written to disk or to the log. The model is in the image and the container has no internet.
"""

from __future__ import annotations

import io
import os
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, UploadFile

MODEL_DIR = os.environ.get("KOMET_STT_MODEL_DIR", "/models/small.en")
THREADS = int(os.environ.get("KOMET_STT_THREADS", "4"))
MAX_BYTES = 25 * 1024 * 1024  # one recording; the same size komet-core allows
MAX_SECONDS = 600
SAMPLE_RATE = 16000


class Engine:
    """The speech model, loaded once. One recording at a time: a second request waits for the first."""

    def __init__(self, model_dir: str = MODEL_DIR, threads: int = THREADS):
        # Imported here: the unit tests run without the speech engine installed.
        from faster_whisper import WhisperModel
        from faster_whisper.audio import decode_audio

        self._decode = decode_audio
        self._model = WhisperModel(model_dir, device="cpu", compute_type="int8", cpu_threads=threads,
                                   local_files_only=True)
        self._lock = threading.Lock()

    def decode(self, data: bytes):
        """The recording as 16 kHz mono samples, whatever container the browser used (WebM, Ogg, MP4, WAV)."""
        return self._decode(io.BytesIO(data), sampling_rate=SAMPLE_RATE)

    def transcribe(self, samples, language: str = "") -> str:
        # An English-only model is always given English; another model gets the language komet-core sent, if any.
        lang = (language or None) if self._model.model.is_multilingual else "en"
        with self._lock:
            # vad_filter: parts without speech are dropped first, so silence does not become invented words.
            segments, _ = self._model.transcribe(samples, language=lang, beam_size=5, vad_filter=True,
                                                 condition_on_previous_text=False, without_timestamps=True)
            return " ".join(s.text.strip() for s in segments).strip()


class BodyLimit:
    """Refuse a request body larger than `limit` before it is parsed, with or without a Content-Length."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.limit:
            return await self._refuse(send)
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise ValueError("request body too large")  # the route answers 400; nothing more is read
            return message

        await self.app(scope, limited, send)

    @staticmethod
    async def _refuse(send):
        body = b'{"detail":"that recording is too large"}'
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


ENGINE = None  # the loaded model; kept here, not on app.state, which did not keep it once a test client closed


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    global ENGINE
    if ENGINE is None and os.environ.get("KOMET_STT_LOAD", "1") == "1":
        engine = Engine()
        try:
            import numpy as np

            engine.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32))  # first use is slower; spend it here
        except Exception as exc:  # noqa: BLE001 - a failed warm-up must not stop the service
            print(f"warm-up failed: {type(exc).__name__}", flush=True)
        ENGINE = engine
    yield


app = FastAPI(title="komet-stt", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(BodyLimit, limit=MAX_BYTES + 1024 * 1024)  # the recording plus the form around it


@app.get("/health")
def health() -> dict:
    return {"ok": ENGINE is not None}


@app.post("/v1/audio/transcriptions")
def transcriptions(file: UploadFile = File(...), model: str = Form(""), language: str = Form("")) -> dict:  # noqa: ARG001
    """OpenAI's route as komet-core calls it: form fields file, model and (optional) language; answers {"text"}.
    `model` is accepted and ignored: this service has one model, the one in its image."""
    engine = ENGINE
    if engine is None:
        raise HTTPException(503, "the speech model is not loaded")
    data = file.file.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(400, "the recording is empty")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "that recording is too large")
    try:
        samples = engine.decode(data)
    except Exception:  # noqa: BLE001 - whatever the decoder says, the caller sent something that is not audio
        raise HTTPException(400, "that recording could not be read") from None
    seconds = len(samples) / SAMPLE_RATE
    if seconds > MAX_SECONDS:
        raise HTTPException(413, "that recording is too long")
    started = time.monotonic()
    text = engine.transcribe(samples, language.strip().lower()[:8])
    # Times only: what was said is never logged.
    print(f"transcribed audio_seconds={seconds:.1f} seconds={time.monotonic() - started:.1f}", flush=True)
    return {"text": text}
