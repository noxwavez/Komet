"""Repository-level configuration the hub stack depends on: the feature file and the pins in versions.lock.
"""

import re
from pathlib import Path

import yaml

from komet.config import config_dir

REPO = Path(__file__).resolve().parents[3]


def test_every_feature_has_a_reason_when_off():
    feats = yaml.safe_load((config_dir() / "features.yaml").read_text(encoding="utf-8"))
    for name, f in feats["features"].items():
        assert isinstance(f["enabled"], bool), name
        if not f["enabled"]:
            assert f.get("reason"), f"{name} is OFF without a reason"


def _lock_strings(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from _lock_strings(v)
    elif node is not None:
        yield str(node)


def test_images_and_python_pins_match_versions_lock():
    lock = yaml.safe_load((REPO / "versions.lock").read_text(encoding="utf-8"))
    pinned = set(_lock_strings(lock))
    # No third-party image outside versions.lock.
    compose = "".join(f.read_text(encoding="utf-8") for f in sorted((REPO / "compose").glob("docker-compose.hub*.yml")))
    third_party = [i for i in re.findall(r"^\s+image:\s*(\S+)", compose, re.M) if not i.startswith("komet/")]
    bases = [m for d in (REPO / "services").glob("*/Dockerfile")
             for m in re.findall(r"^(?:FROM|COPY --from=)\s*(\S+)", d.read_text(encoding="utf-8"), re.M)]
    assert third_party and bases
    # Every image is in the lock word for word.
    for image in third_party + bases:
        assert image in pinned, image
    for req in [*(REPO / "services").glob("*/requirements*.txt"), REPO / "requirements-dev.txt"]:
        for line in req.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                name, _, ver = line.partition("==")
                assert ver, f"{req.name}: {line} is not pinned"
                key = name.lower().replace("_", "-")
                listed = {k.lower().replace("_", "-"): str(v) for k, v in lock["python"].items()}
                assert listed.get(key) == ver, f"{req.parent.name}/{req.name}: {line} not in versions.lock"


def test_no_speech_output_code_or_image_build_enters_the_repo():
    # KOMET listens but does not speak: no image of its own carries a speaking engine and no workflow pulls one.
    for dockerfile in (REPO / "services").glob("*/Dockerfile"):
        assert not re.search(r"espeak|phonemizer", dockerfile.read_text(encoding="utf-8"), re.I), dockerfile
    for workflow in (REPO / ".github/workflows").glob("*.yml"):
        text = workflow.read_text(encoding="utf-8")
        assert not re.search(r"espeak|phonemizer", text, re.I), workflow
