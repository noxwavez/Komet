"""komet-stt's route as komet-core calls it, with a stand-in for the speech engine (the engine itself is only in
the image). What is checked: the form komet-core sends is accepted, the answer has the shape komet-core reads,
sizes are limited before and after parsing, and what was said never reaches the log."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import main  # noqa: E402


class FakeEngine:
    def __init__(self, text="what time is high tide", seconds=2.0, broken=False):
        self.text, self.seconds, self.broken = text, seconds, broken
        self.decoded, self.languages = [], []

    def decode(self, data):
        if self.broken:
            raise RuntimeError("Invalid data found when processing input")
        self.decoded.append(data)
        return [0.0] * int(self.seconds * main.SAMPLE_RATE)

    def transcribe(self, samples, language=""):
        self.languages.append(language)
        return self.text


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setenv("KOMET_STT_LOAD", "0")  # no test loads the real model
    fake = FakeEngine()
    monkeypatch.setattr(main, "ENGINE", fake)
    return fake


def post(client, body=b"RIFF-not-really-audio", **fields):
    return client.post("/v1/audio/transcriptions", files={"file": ("audio.webm", body, "audio/webm")},
                       data={"model": "small.en", **fields})


def test_the_form_komet_core_sends_gets_the_text_back(engine, capsys):
    with TestClient(main.app) as client:
        r = post(client, language="en")
    assert r.status_code == 200 and r.json() == {"text": "what time is high tide"}
    assert engine.decoded == [b"RIFF-not-really-audio"] and engine.languages == ["en"]
    out = capsys.readouterr()
    assert "transcribed audio_seconds=2.0" in out.out
    assert "tide" not in out.out + out.err  # times only; what was said is never logged


def test_the_language_field_is_optional_and_the_model_field_is_ignored(engine):
    with TestClient(main.app) as client:
        r = client.post("/v1/audio/transcriptions", files={"file": ("audio.webm", b"x", "audio/webm")},
                        data={"model": "some-other-model"})
    assert r.status_code == 200 and engine.languages == [""]


def test_a_request_without_a_file_is_refused(engine):
    with TestClient(main.app) as client:
        r = client.post("/v1/audio/transcriptions", data={"model": "small.en"})
    assert r.status_code == 422 and engine.decoded == []


def test_an_empty_recording_is_refused(engine):
    with TestClient(main.app) as client:
        r = post(client, body=b"")
    assert r.status_code == 400 and engine.decoded == []


def test_something_that_is_not_audio_is_refused_without_repeating_the_decoder(engine):
    engine.broken = True
    with TestClient(main.app) as client:
        r = post(client)
    assert r.status_code == 400 and r.json() == {"detail": "that recording could not be read"}


def test_a_recording_that_is_too_long_is_refused_before_the_model_runs(engine):
    engine.seconds = main.MAX_SECONDS + 1
    with TestClient(main.app) as client:
        r = post(client)
    assert r.status_code == 413 and engine.languages == []


def test_a_body_over_the_limit_is_refused_before_it_is_parsed(engine, monkeypatch):
    monkeypatch.setattr(main, "MAX_BYTES", 1000)
    with TestClient(main.app) as client:
        declared = post(client, body=b"a" * (main.MAX_BYTES + 2 * 1024 * 1024 + 26 * 1024 * 1024))
        within_the_body_limit = post(client, body=b"a" * 2000)
    assert declared.status_code == 413 and within_the_body_limit.status_code == 413
    assert engine.decoded == []


def test_a_body_sent_in_pieces_with_no_length_is_stopped_at_the_limit(engine):
    seen = []

    def pieces():
        boundary = b"--komet\r\n"
        yield boundary + b'Content-Disposition: form-data; name="file"; filename="audio.webm"\r\n'
        yield b"Content-Type: audio/webm\r\n\r\n"
        for _ in range(40):  # 40 MB if nothing stops it
            seen.append(1)
            yield b"a" * (1024 * 1024)
        yield b"\r\n--komet--\r\n"

    with TestClient(main.app) as client:
        r = client.post("/v1/audio/transcriptions", content=pieces(),
                        headers={"content-type": "multipart/form-data; boundary=komet"})
    assert r.status_code == 400 and engine.decoded == []


def test_health_says_whether_the_model_is_loaded(engine, monkeypatch):
    with TestClient(main.app) as client:
        assert client.get("/health").json() == {"ok": True}
        monkeypatch.setattr(main, "ENGINE", None)
        assert client.get("/health").json() == {"ok": False}
        assert post(client).status_code == 503


def test_there_is_no_other_route(engine):
    with TestClient(main.app) as client:
        for path in ("/docs", "/openapi.json", "/redoc", "/v1/models", "/v1/audio/speech", "/"):
            assert client.get(path).status_code == 404, path
    paths = sorted(r.path for r in main.app.routes)
    assert paths == ["/health", "/v1/audio/transcriptions"]
