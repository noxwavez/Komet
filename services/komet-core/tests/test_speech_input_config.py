"""Speech input: one container built on the computer from services/komet-stt, on its own internal network with
komet-core alone, on the processor, with no port, no folder and no internet; its image named by the hash of its
files, its model and its engine pinned. The licence report and the measurements behind the choice of engine and
model: docs/SPEECH-INPUT-LICENCES.md.
"""

import hashlib
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
COMPOSE = yaml.safe_load((REPO / "compose/docker-compose.hub.yml").read_text(encoding="utf-8"))
LOCK = yaml.safe_load((REPO / "versions.lock").read_text(encoding="utf-8"))
SERVICE = REPO / "services" / "komet-stt"


def test_the_container_is_on_the_processor_closed_in_and_reached_by_komet_core_alone():
    svc = COMPOSE["services"]["komet-stt"]
    assert svc["build"] == {"context": "..", "dockerfile": "services/komet-stt/Dockerfile"}
    # It always starts, compose names the container, and komet-core is the only other end of its network.
    assert "profiles" not in svc and "container_name" not in svc
    for absent in ("ports", "volumes", "gpus", "deploy", "extra_hosts", "devices", "privileged", "network_mode"):
        assert absent not in svc, absent
    assert svc["read_only"] is True and svc["tmpfs"] == ["/tmp:size=96m,mode=1777"]
    assert svc["cap_drop"] == ["ALL"] and svc["security_opt"] == ["no-new-privileges:true"]
    assert svc["pids_limit"] == 128 and svc["mem_limit"] == "2g" and svc["cpus"] == 4
    assert svc["environment"] == {"KOMET_STT_THREADS": "4"}
    assert svc["networks"] == ["speech"] and COMPOSE["networks"]["speech"] == {"internal": True}
    on_speech = {n for n, s in COMPOSE["services"].items() if "speech" in (s.get("networks") or [])}
    assert on_speech == {"komet-stt", "komet-core"}


def content_sha256() -> str:
    """SHA-256 over the files that make the image: name, a zero byte, the text with LF line ends, a zero byte."""
    h = hashlib.sha256()
    files = sorted((p for p in SERVICE.rglob("*") if p.is_file() and "tests" not in p.relative_to(SERVICE).parts
                    and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts),
                   key=lambda p: p.relative_to(SERVICE).as_posix())  # the same order on Windows and Linux
    assert [p.relative_to(SERVICE).as_posix() for p in files] == [
        "Dockerfile", "app/__init__.py", "app/main.py", "requirements-engine.txt", "requirements.txt"]
    for p in files:
        h.update(p.relative_to(SERVICE).as_posix().encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def test_the_image_tag_is_the_hash_of_the_service_files():
    # The updater keeps a second name for KOMET's four versioned images only. This image is named by what is in
    # it instead: any change to the service's files must change the tag here and in versions.lock, so a version
    # of KOMET never finds another version's service under its own tag.
    digest = content_sha256()
    assert LOCK["speech_stt"]["content_sha256"] == digest, f"services/komet-stt changed: its hash is now {digest}"
    assert LOCK["speech_stt"]["image"] == f"komet/stt:{digest[:12]}"
    assert COMPOSE["services"]["komet-stt"]["image"] == LOCK["speech_stt"]["image"]
    # Not one of the names tagged with KOMET's version (komet/komet-core and the like).
    assert not re.match(r"^komet/komet-", LOCK["speech_stt"]["image"])


def test_the_model_is_pinned_checked_and_in_the_image():
    dockerfile = (SERVICE / "Dockerfile").read_text(encoding="utf-8")
    lock = LOCK["speech_stt"]
    assert f"ARG MODEL=https://huggingface.co/{lock['model']}/resolve/{lock['model_revision']}\n" in dockerfile
    adds = re.findall(r"^ADD --chmod=644 --checksum=sha256:([0-9a-f]{64}) \$\{MODEL\}/(\S+) /models/small\.en/(\S+)$",
                      dockerfile, re.M)
    assert [(a[1], a[2]) for a in adds] == [(n, n) for n in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")]
    assert adds[0][0] == lock["model_sha256"]
    assert len(re.findall(r"^ADD ", dockerfile, re.M)) == 4 and "curl" not in dockerfile and "wget" not in dockerfile
    assert "HF_HUB_OFFLINE=1" in dockerfile and dockerfile.count("\nUSER ") == 1 and "\nUSER 10004\n" in dockerfile
    main = (SERVICE / "app/main.py").read_text(encoding="utf-8")
    assert 'device="cpu"' in main and "local_files_only=True" in main
    assert not re.search(r"^\s*(import|from)\s+(urllib|requests|httpx|socket|subprocess)\b", main, re.M)


def test_the_engine_is_pinned_in_versions_lock():
    pins = {k.lower(): str(v) for k, v in LOCK["python"].items()}
    lines = [ln for ln in (SERVICE / "requirements-engine.txt").read_text(encoding="utf-8").splitlines()
             if ln and not ln.startswith("#")]
    assert [ln.split("==")[0] for ln in lines] == [
        "faster-whisper", "ctranslate2", "av", "tokenizers", "onnxruntime", "huggingface-hub", "numpy"]
    for ln in lines:
        name, ver = ln.split("==")
        assert pins[name] == ver, ln
    assert pins["av"].startswith("18.")  # faster-whisper 1.2.1 does not run on PyAV 19


def test_no_workflow_builds_or_pushes_the_speech_image_and_no_other_image_carries_the_engine():
    for workflow in (REPO / ".github/workflows").glob("*.yml"):
        text = workflow.read_text(encoding="utf-8")
        assert "komet/stt" not in text and "services/komet-stt/Dockerfile" not in text, workflow
        assert "requirements-engine" not in text, workflow
    for dockerfile in (REPO / "services").glob("*/Dockerfile"):
        if dockerfile.parent.name != "komet-stt":
            assert not re.search(r"whisper|ctranslate2|\bav==", dockerfile.read_text(encoding="utf-8"), re.I), dockerfile
    for req in (REPO / "services").glob("*/requirements*.txt"):
        if req.parent.name != "komet-stt":
            assert not re.search(r"whisper|ctranslate2|^av==", req.read_text(encoding="utf-8"), re.I | re.M), req
