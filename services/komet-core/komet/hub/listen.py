"""The hub's hearing: a recording from the page's microphone button, turned into text by the local speech service.

The page records only while the person holds the button's state on (press to start, press to stop) and sends
that one recording; komet-core passes it to komet-stt (faster-whisper on the processor, the model in its image,
no way out) and gives the text back for the message box. The person reads it and sends it, or not. Nothing is
kept: no audio and no text is written anywhere, here or in the speech service. Only komet-core reaches it.
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import httpx

MAX_BYTES = 25 * 1024 * 1024  # one recording; komet-stt's own limit
KINDS = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a", "audio/wav": "wav", "audio/x-wav": "wav", "audio/mpeg": "mp3"}


class ListenError(RuntimeError):
    """A fixed message for the page; nothing of the speech service's answer is passed on."""

    def __init__(self, text: str, status: int = 502):
        super().__init__(text)
        self.status = status


def kind_of(content_type) -> str:
    """The file ending for a recording's type as the browser names it (parameters such as codecs=opus are left out)."""
    base = content_type.split(";", 1)[0].strip().lower() if isinstance(content_type, str) else ""
    if base not in KINDS:
        raise ListenError("That is not a recording KOMET can read.", 415)
    return KINDS[base]


class Listener:
    def __init__(self, base_url: str, *, transport=None, timeout: float = 120.0):
        parsed = urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise ValueError("A speech service address is required.")
        self._timeout = timeout
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), transport=transport, trust_env=False, follow_redirects=False,
                                         timeout=httpx.Timeout(5.0, read=timeout, write=30.0))

    async def close(self) -> None:
        await self._client.aclose()

    async def ready(self) -> bool:
        try:
            answer = await self._client.get("/health", timeout=3.0)
            return answer.status_code == 200 and answer.json().get("ok") is True
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    async def hear(self, data: bytes, content_type) -> str:
        """The words of one recording; an empty text when nothing was said."""
        ending = kind_of(content_type)
        if not data:
            raise ListenError("The recording is empty.", 400)
        if len(data) > MAX_BYTES:
            raise ListenError("That recording is too large.", 413)
        try:
            async with asyncio.timeout(self._timeout):
                answer = await self._client.post("/v1/audio/transcriptions", files={"file": ("recording." + ending, data, "application/octet-stream")},
                                                 data={"model": "komet", "language": "en"})
        except (TimeoutError, httpx.HTTPError):
            raise ListenError("The speech service did not answer.") from None
        if answer.status_code in (400, 413):
            raise ListenError("That recording could not be read." if answer.status_code == 400 else "That recording is too long.", answer.status_code)
        if answer.status_code != 200:
            raise ListenError("The speech service is not ready.", 503 if answer.status_code == 503 else 502)
        try:
            text = answer.json()["text"]
        except (ValueError, KeyError, TypeError):
            raise ListenError("The speech service gave an answer that could not be read.") from None
        if not isinstance(text, str) or len(text) > 20_000:
            raise ListenError("The speech service gave an answer that could not be read.")
        return " ".join(text.split())
