"""Speech input in the hub: one recording from the page goes to the local speech service; its words come back; nothing is kept."""
import asyncio

import httpx
import pytest
from test_hub_gateway import BROWSER, KEY, Hub

from komet.hub.listen import MAX_BYTES, Listener, ListenError, kind_of

SOUND = b"\x1aE\xdf\xa3" + b"\x00" * 64  # the start of a WebM file; the stand-in service does not decode it


class FakeSpeech:
    def __init__(self):
        self.got, self.status, self.answer, self.ok = [], 200, {"text": "  list the  files\n in my folder "}, True

    def __call__(self, request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": self.ok})
        assert request.url.path == "/v1/audio/transcriptions" and request.headers["content-type"].startswith("multipart/form-data")
        self.got.append(request.content)
        return httpx.Response(self.status, json=self.answer if self.status == 200 else {"detail": "secret detail " + KEY})


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def heard(tmp_path):
    service = FakeSpeech()
    made = Hub(tmp_path, listener=Listener("http://komet-stt:8713", transport=httpx.MockTransport(service)))
    made.service = service
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


def sound(kind="audio/webm;codecs=opus"):
    return {"origin": BROWSER["origin"], "content-type": kind}


def test_a_recording_comes_back_as_words_for_the_message_box(heard):
    async def scenario():
        async with heard.signed() as client:
            assert (await client.get("/hub/api/me")).json()["listen"] is True
            assert (await client.get("/hub/api/system")).json()["listen"] is True
            answer = await client.post("/hub/api/listen", content=SOUND, headers=sound())
            assert answer.status_code == 200 and answer.json() == {"text": "list the files in my folder"}
            sent = heard.service.got[0]
            assert SOUND in sent and b'filename="recording.webm"' in sent and b'name="language"' in sent
            assert [call for call in heard.engine.calls if call[0] == "POST"] == []  # hearing sends nothing to the agent
            heard.service.ok = False
            assert (await client.get("/hub/api/system")).json()["listen"] is False

    run(scenario())


def test_only_a_signed_in_person_on_the_hub_page_is_heard(heard):
    async def scenario():
        async with heard.client() as nobody:
            assert (await nobody.post("/hub/api/listen", content=SOUND, headers=sound())).status_code == 401
        async with heard.signed() as client:
            elsewhere = {"origin": "http://evil.example", "content-type": "audio/webm"}
            assert (await client.post("/hub/api/listen", content=SOUND, headers=elsewhere)).status_code == 403
            assert heard.service.got == []

    run(scenario())


@pytest.mark.parametrize("kind, body, status", [
    ("application/json", b"{}", 415), ("text/plain", b"hello", 415), ("video/webm", SOUND, 415), ("audio/webm", b"", 400),
])
def test_what_is_not_a_recording_never_reaches_the_speech_service(heard, kind, body, status):
    async def scenario():
        async with heard.signed() as client:
            answer = await client.post("/hub/api/listen", content=body, headers=sound(kind))
            assert answer.status_code == status and heard.service.got == []

    run(scenario())


def test_a_recording_that_is_too_large_is_refused_by_its_declared_and_by_its_real_size(heard):
    async def scenario():
        async with heard.signed() as client:
            declared = {**sound(), "content-length": str(MAX_BYTES + 1)}
            assert (await client.post("/hub/api/listen", content=b"x", headers=declared)).status_code in (400, 413)
            assert heard.service.got == []

    run(scenario())
    with pytest.raises(ListenError) as refused:
        run(Listener("http://komet-stt:8713", transport=httpx.MockTransport(heard.service)).hear(b"x" * (MAX_BYTES + 1), "audio/webm"))
    assert refused.value.status == 413 and heard.service.got == []


@pytest.mark.parametrize("status, answer, expected, text", [
    (400, None, 400, "could not be read"), (413, None, 413, "too long"), (503, None, 503, "not ready"), (500, None, 502, "not ready"),
    (200, {"words": "x"}, 502, "could not be read"), (200, {"text": 5}, 502, "could not be read"),
    (200, {"text": "x" * 20_001}, 502, "could not be read"),
])
def test_the_speech_services_own_words_are_never_passed_on(heard, status, answer, expected, text):
    async def scenario():
        heard.service.status, heard.service.answer = status, answer
        async with heard.signed() as client:
            got = await client.post("/hub/api/listen", content=SOUND, headers=sound("audio/ogg"))
            assert got.status_code == expected and text in got.json()["error"] and "secret" not in got.text and KEY not in got.text

    run(scenario())


def test_silence_is_an_empty_text_and_a_service_that_is_down_says_so(heard):
    async def scenario():
        heard.service.answer = {"text": "   "}
        async with heard.signed() as client:
            assert (await client.post("/hub/api/listen", content=SOUND, headers=sound())).json() == {"text": ""}

    run(scenario())

    def down(request):
        raise httpx.ConnectError("down", request=request)

    listener = Listener("http://komet-stt:8713", transport=httpx.MockTransport(down))
    with pytest.raises(ListenError, match="did not answer"):
        run(listener.hear(SOUND, "audio/webm"))
    assert run(listener.ready()) is False


def test_a_hub_without_the_speech_service_shows_no_button_and_refuses(tmp_path):
    hub = Hub(tmp_path)

    async def scenario():
        async with hub.signed() as client:
            assert (await client.get("/hub/api/me")).json()["listen"] is False and (await client.get("/hub/api/system")).json()["listen"] is None
            assert (await client.post("/hub/api/listen", content=SOUND, headers=sound())).status_code == 409

    run(scenario())
    hub.accounts.close()
    hub.conversations.close()


def test_the_kinds_of_recording_and_the_service_address():
    assert kind_of("audio/webm;codecs=opus") == "webm" and kind_of("Audio/OGG; codecs=opus") == "ogg" and kind_of("audio/mp4") == "m4a"
    for bad in (None, "", "audio/", "audio/webm2", "application/octet-stream"):
        with pytest.raises(ListenError):
            kind_of(bad)
    for bad in ("komet-stt:8713", "http://user:pw@komet-stt:8713", "http://komet-stt:8713/?x=1", "ftp://komet-stt"):
        with pytest.raises(ValueError):
            Listener(bad)


def test_the_page_has_the_button_hidden_until_the_hub_says_it_can_hear(heard):
    async def scenario():
        async with heard.client() as client:
            page, script = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text
        # The button became an icon, and a person can switch it off: it shows only when the hub can hear and the switch is on.
        assert 'id="mic" type="button" class="icon" hidden' in page and 'id="sys-listen"' in page
        assert "getUserMedia({audio:true})" in script and "api/listen" in script
        assert 'hears=me.listen===true' in script and '$("mic").hidden=!on' in script
        assert "track.stop()" in script  # the microphone is let go when the recording ends

    run(scenario())
