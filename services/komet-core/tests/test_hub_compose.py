"""The hub stack: third-party images by digest and in versions.lock, the engine never published, the hub local only."""
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
HUB = REPO / "compose" / "docker-compose.hub.yml"
INTERNET = REPO / "compose" / "docker-compose.hub.internet.yml"


def stack():
    return yaml.safe_load(HUB.read_text(encoding="utf-8"))


def test_third_party_images_are_digests_named_in_versions_lock():
    lock = yaml.safe_load((REPO / "versions.lock").read_text(encoding="utf-8"))
    services = stack()["services"]
    engine = (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8")
    assert re.findall(r"^FROM\s+(\S+)", engine, re.M) == [lock["agent_engine"]["image"]]
    assert services["komet-engine"]["image"].startswith("komet/komet-engine:")
    assert services["komet-engine"]["build"] == {"context": "..", "dockerfile": "services/komet-engine/Dockerfile"}
    assert services["komet-ollama"]["image"] == lock["hub_ollama"]["image"]
    for name, service in services.items():
        image = service["image"]
        assert image.startswith("komet/") or re.fullmatch(r"[\w./-]+@sha256:[0-9a-f]{64}", image), (name, image)


def test_only_the_hub_is_published_and_only_to_this_computer():
    services = stack()["services"]
    assert set(services) == {"komet-ollama", "komet-engine", "komet-stt", "komet-core"}  # komet-stt: speech input
    for name in ("komet-engine", "komet-ollama", "komet-stt"):
        assert "ports" not in services[name], name
    assert services["komet-core"]["ports"] == ["127.0.0.1:${KOMET_HUB_PORT:-3090}:3090"]
    for service in services.values():
        assert "network_mode" not in service and not service.get("privileged")


def test_what_the_computer_says_of_the_backups_is_only_read_and_by_the_gateway_alone():
    services = stack()["services"]
    assert "${KOMET_HOME:?}/said:/said:ro" in services["komet-core"]["volumes"]
    # Settings shows where KOMET's folder is; the hub gets the name of it, and not the folder
    assert services["komet-core"]["environment"]["KOMET_HUB_HOME"] == "${KOMET_HOME:?}"
    assert not any(str(volume).startswith("${KOMET_HOME:?}:") for volume in services["komet-core"]["volumes"])
    everything = [volume for service in services.values() for volume in service.get("volumes", [])]
    assert sum("/said" in volume for volume in everything) == 1 and not any("vault" in volume or "backups" in volume for volume in everything)


def test_the_engine_has_no_way_out_unless_the_internet_file_is_named():
    compose = stack()
    assert compose["networks"]["engine"] == {"internal": True}
    assert compose["services"]["komet-engine"]["networks"] == ["engine"]
    extra = yaml.safe_load(INTERNET.read_text(encoding="utf-8"))
    # With the file named, the engine still has no route out of its own.
    # Before, the file put the engine on an open network, from which this computer and the home network could be reached.
    assert set(extra["services"]) == {"komet-engine", "komet-egress", "komet-core"}
    assert all("ports" not in service for service in extra["services"].values())
    assert extra["networks"] == {"engine-out": {"internal": True}, "out": {}}
    engine, egress = extra["services"]["komet-engine"], extra["services"]["komet-egress"]
    assert engine["networks"] == ["engine", "engine-out"]  # two closed networks: the gateway's, and the proxy's
    assert egress["networks"] == ["engine-out", "out"]
    assert [name for name, service in extra["services"].items() if "out" in service.get("networks", [])] == ["komet-egress"]
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert engine["environment"][name] == "http://komet-egress:3128"
    assert engine["environment"]["NO_PROXY"] == engine["environment"]["no_proxy"] == "komet-ollama,komet-core,localhost,127.0.0.1"
    assert egress["read_only"] is True and egress["cap_drop"] == ["ALL"] and egress["security_opt"] == ["no-new-privileges:true"]
    assert "volumes" not in egress and "environment" not in egress and "gpus" not in egress
    assert extra["services"]["komet-core"] == {"environment": {"KOMET_HUB_INTERNET": "1"}}
    assert compose["services"]["komet-core"]["environment"]["KOMET_HUB_INTERNET"] == "0"
    dockerfile = (REPO / "services" / "komet-egress" / "Dockerfile").read_text(encoding="utf-8")
    assert "pip install" not in dockerfile and "USER 10005" in dockerfile and 'CMD ["python", "/srv/proxy.py"]' in dockerfile


def test_the_engine_key_is_required_and_never_given_a_default():
    text = HUB.read_text(encoding="utf-8")
    assert text.count("${KOMET_ENGINE_KEY:?}") == 2 and "KOMET_ENGINE_KEY:-" not in text
    services = stack()["services"]
    assert "OH_SESSION_API_KEYS_0" in services["komet-engine"]["environment"]
    assert services["komet-core"]["environment"]["KOMET_ENGINE_URL"] == "http://komet-engine:8000"


def test_the_agent_model_alias_is_the_locked_one_and_ollama_stays_local():
    lock = yaml.safe_load((REPO / "versions.lock").read_text(encoding="utf-8"))
    services = stack()["services"]
    assert services["komet-core"]["environment"]["KOMET_HUB_MODEL"] == "${KOMET_HUB_MODEL:-" + lock["agent_model"]["alias"] + "}"
    assert services["komet-ollama"]["environment"]["OLLAMA_NO_CLOUD"] == "true"
    assert services["komet-core"]["environment"]["KOMET_HUB_CONTEXT"] == "${KOMET_HUB_CONTEXT:-" + str(lock["agent_model"]["context"]) + "}"
    assert services["komet-core"]["environment"]["KOMET_HUB_STREAM"] == "${KOMET_HUB_STREAM:-1}"  # word by word unless turned off
    script = (REPO / "scripts" / "hub" / "komet-hub.sh").read_text(encoding="utf-8")
    # The context is a setting of the computer (`komet-hub.sh context`): the script holds the locked
    # size as its default and writes whichever is chosen into the alias, so the figure is not in the num_ctx line.
    context = lock["agent_model"]["context"]
    assert lock["agent_model"]["base"] in script and f"CONTEXT_DEFAULT={context} " in script
    assert "PARAMETER num_ctx %s\\nPARAMETER num_batch " + str(lock["agent_model"]["batch"]) in script
    assert lock["agent_model"]["alias"] == f"komet-gemma-{context // 1024}k"
    # Another model may be chosen (`komet-hub.sh model use`): the alias is made from the model in use, and
    # KOMET's own keeps the names it had. test_hub_models.py runs the script's function against the gateway's.
    assert 'if [ "$1" = "$MODEL_OWN" ]; then printf \'komet-gemma-%sk\' "$2"' in script
    core = services["komet-core"]["environment"]
    assert core["KOMET_HUB_MODEL_OWN"] == lock["agent_model"]["base"]
    assert core["KOMET_HUB_MODEL_BASE"] == "${KOMET_HUB_MODEL_BASE:-" + lock["agent_model"]["base"] + "}"
    assert core["KOMET_HUB_LOADED"] == services["komet-ollama"]["environment"]["OLLAMA_KEEP_ALIVE"] == "${KOMET_HUB_LOADED:--1}"
    # what the model has read is kept at 8 bits on the card, as locked; the room left free on the card is unchanged
    cache = lock["agent_model"]["kv_cache"]
    ollama = services["komet-ollama"]["environment"]
    assert ollama["LLAMA_ARG_CACHE_TYPE_K"] == ollama["LLAMA_ARG_CACHE_TYPE_V"] == "${KOMET_KV_CACHE:-" + cache + "}"
    assert ollama["LLAMA_ARG_FIT_TARGET"] == "${KOMET_FIT_TARGET_MIB:-2560}"
    # the memory for conversations already read: the model server's own figure unless the computer was found to have the room
    assert ollama["LLAMA_ARG_CACHE_RAM"] == "${KOMET_CONVERSATION_RAM_MIB:-8192}"


def test_there_is_no_voice_service_and_nothing_else_asks_for_the_graphics_card():
    # KOMET does not speak. The card is the model's alone.
    compose = stack()
    assert "komet-voice" not in compose["services"] and "voice" not in compose["networks"]
    assert [name for name, service in compose["services"].items() if "gpus" in service] == ["komet-ollama"]
    assert not [key for key in compose["services"]["komet-core"]["environment"] if "VOICE" in key]


def test_speech_input_is_shut_in_on_the_processor_and_is_the_locked_image():
    compose = stack()
    stt, core = compose["services"]["komet-stt"], compose["services"]["komet-core"]
    lock = yaml.safe_load((REPO / "versions.lock").read_text(encoding="utf-8"))
    assert stt["image"] == lock["speech_stt"]["image"] and stt["build"] == {"context": "..", "dockerfile": "services/komet-stt/Dockerfile"}
    assert compose["networks"]["speech"] == {"internal": True} and stt["networks"] == ["speech"]
    assert stt["cap_drop"] == ["ALL"] and stt["security_opt"] == ["no-new-privileges:true"] and stt["read_only"] is True
    assert "gpus" not in stt and "ports" not in stt and "volumes" not in stt
    assert [name for name, service in compose["services"].items() if "speech" in service["networks"]] == ["komet-stt", "komet-core"]
    assert core["environment"]["KOMET_HUB_LISTEN_URL"] == "http://komet-stt:8713" and "komet-stt" in core["depends_on"]
    # The service's own values are checked in tests/test_speech_input_config.py.


def test_the_engine_image_only_adds_workspace_tools_and_runs_as_the_engines_own_user():
    lines = [ln for ln in (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8").splitlines()
             if ln and not ln.startswith("#")]
    # One more COPY since the hub has a memory: the `remember` program the agent runs to ask for a note.
    # And one more since the hub shows documents: the reader that prints a document's text (doctext.py).
    # And one more since the agent can be given the engine's browser: the policy file that keeps it from calling out by itself.
    # And one more since the engine's one browser is handed from conversation to conversation: KOMET's own hand on it (browsershot.py).
    # Since the hub shows a document's pages there is one step as root before the COPY lines (LibreOffice without a
    # screen and three font families, from the base image's Debian) and one more COPY (docpages.py, KOMET's own
    # program that runs it). They are checked here and then taken out, so the lines below count what they counted.
    office, pager = lines[2:9], "COPY --chown=root:root --chmod=0555 services/komet-engine/docpages.py /opt/komet/docpages.py"
    assert [ln.split()[0] for ln in office] == ["RUN", "&&", "&&", "fonts-liberation2", "&&", "&&", "&&"]
    step = " ".join(office)
    assert "apt-get install -y --no-install-recommends libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui" in step
    assert "rm -rf /var/lib/apt/lists/*" in step and "/opt/komet-office-versions.txt" in step
    for never in ("default-jre", "java", "libreoffice-base", "libreoffice-gtk", "libreoffice-qt", "libreoffice-kf", "x11", "curl", "wget",
                  "add-apt", "http"):
        assert never not in step, never   # no Java, no database part, no screen parts, no other source of packages
    assert lines.index(pager) == lines.index("COPY --chown=root:root --chmod=0555 services/komet-engine/doctext.py /opt/komet/doctext.py") + 1
    # And one more COPY since old and OpenDocument files are laid out: docsniff.py, which docpages.py looks at a document with.
    sniffer = pager.replace("docpages", "docsniff")
    assert lines.index(sniffer) == lines.index(pager) + 1
    # And two more, of one file under two names, since the agent could not start LibreOffice from its own shell: the image's
    # LD_LIBRARY_PATH hides LibreOffice's libraries from it (libreglo.so not found).
    names = [f"COPY --chown=root:root --chmod=0555 services/komet-engine/soffice /usr/local/bin/{name}" for name in ("soffice", "libreoffice")]
    assert [lines.index(name) for name in names] == [lines.index(sniffer) + 1, lines.index(sniffer) + 2]
    shell = (REPO / "services" / "komet-engine" / "soffice").read_text(encoding="utf-8").splitlines()
    assert shell[0] == "#!/bin/sh" and shell[-2:] == ["unset LD_LIBRARY_PATH", 'exec /usr/lib/libreoffice/program/soffice "$@"']
    # And one more for Fork chat: the program that lays a copied conversation down with a folder of its own, after the clean-up's.
    copier = "COPY --chown=root:root --chmod=0555 services/komet-engine/copychat.py /opt/komet/copychat.py"
    assert lines[lines.index(copier) - 1].endswith("/opt/komet/sweep.py")
    # And one more since KOMET may write its own file anew: anew.py, which the guard asks and stands right after.
    renewer = "COPY --chown=root:root --chmod=0555 services/komet-engine/anew.py /opt/komet/anew.py"
    assert lines[lines.index(renewer) - 1].endswith("/opt/komet/guard.py")
    short = renewer.replace("anew.py", "shortname.py")  # and the editor's steps with a file's short name, right after it
    assert lines.index(short) == lines.index(renewer) + 1
    # And one more since KOMET searches the web with a program of its own: web-search, the last of the agent's commands.
    searcher = "COPY --chown=root:root --chmod=0555 services/komet-engine/web-search /usr/local/bin/web-search"
    assert lines[lines.index(searcher) - 1].endswith("/opt/komet/when.py")
    painter = searcher.replace("web-search", "web-pictures")  # and web-pictures, which stands right after it
    assert lines.index(painter) == lines.index(searcher) + 1
    giver = "COPY --chown=root:root --chmod=0555 services/komet-engine/webtools.py /opt/komet/webtools.py"  # and the two as tools
    assert lines.index(giver) == lines.index(painter) + 1
    boxer = "COPY --chown=root:root --chmod=0555 services/komet-engine/toolbox.py /opt/komet/toolbox.py"  # what the person adds
    assert lines.index(boxer) == lines.index(giver) + 1
    ruler = searcher.replace("web-search", "check-document")  # what measures a document KOMET made
    maker = searcher.replace("web-search", "make-document")  # and what lays one out
    assert [lines.index(ruler), lines.index(maker)] == [lines.index(boxer) + 1, lines.index(boxer) + 2]
    lines = [ln for ln in lines if ln not in office
             and ln not in (pager, sniffer, copier, renewer, short, searcher, painter, giver, boxer, ruler, maker, *names)]
    # And one more since KOMET has specialists: the `handoff` program the agent runs to ask for one (it only answers).
    # And two more since KOMET has tasks: the `task-add` program the agent runs to ask for one, and the hub's own
    # reader of "<when>" (komet/hub/when.py, the same file in both images). Together they moved the pip lines down by three.
    # And one more since the browser is seen live: browserfeed.py beside browsershot.py. What comes after it moved down by one.
    # And one more since projects have a Brain: the `brain` program, which only reads. It stands after `remember`.
    # And one more since the files of conversations can be flushed or given a time: sweep.py after browserfeed.py, which moved
    # what comes after it down by one again.
    assert [ln.split()[0] for ln in lines] == ["FROM", "USER", *["COPY"] * 12, "RUN", "&&", "USER"]
    assert lines[-1] == "USER openhands" and "ENTRYPOINT" not in "".join(lines) and "CMD" not in "".join(lines)
    assert "pip install" in lines[14] and "pip check" in lines[15] and "curl" not in "".join(lines)
    assert lines[9] == "COPY --chown=root:root --chmod=0555 services/komet-engine/sweep.py /opt/komet/sweep.py"
    assert lines[10] == "COPY --chown=root:root --chmod=0555 services/komet-engine/handoff /usr/local/bin/handoff"
    assert lines[11] == "COPY --chown=root:root --chmod=0555 services/komet-engine/task-add /usr/local/bin/task-add"
    assert lines[12] == "COPY --chown=root:root --chmod=0555 services/komet-core/komet/hub/when.py /opt/komet/when.py"
    assert lines[7] == "COPY --chown=root:root --chmod=0555 services/komet-engine/browsershot.py /opt/komet/browsershot.py"
    assert lines[8] == "COPY --chown=root:root --chmod=0555 services/komet-engine/browserfeed.py /opt/komet/browserfeed.py"
    assert lines[6] == "COPY --chown=root:root --chmod=0555 services/komet-engine/browser-policy.json /etc/chromium/policies/managed/komet.json"
    assert lines[5] == "COPY --chown=root:root --chmod=0555 services/komet-engine/doctext.py /opt/komet/doctext.py"
    assert lines[2] == "COPY --chown=root:root --chmod=0555 services/komet-engine/guard.py /opt/komet/guard.py"  # not the agent's to change
    assert lines[3] == "COPY --chown=root:root --chmod=0555 services/komet-engine/remember /usr/local/bin/remember"
    assert lines[4] == "COPY --chown=root:root --chmod=0555 services/komet-engine/brain /usr/local/bin/brain"


def test_nothing_in_the_engine_gains_privileges_and_the_guard_the_hub_names_is_the_one_in_the_image():
    from komet.hub.agent import GUARD, HOOKS, TOOLS
    assert stack()["services"]["komet-engine"]["security_opt"] == ["no-new-privileges:true"]
    assert GUARD == "python3 /opt/komet/guard.py"
    from komet.hub.agent import BROWSER_STEPS
    assert [(m["matcher"], [h["command"] for h in m["hooks"]]) for m in HOOKS["pre_tool_use"]] == [(tool, [GUARD]) for tool in (*TOOLS, BROWSER_STEPS)]
    assert set(HOOKS) == {"pre_tool_use"}


def test_the_engines_library_fetches_nothing_of_its_own_when_it_starts():
    # Without this, with the internet on: one request to raw.githubusercontent.com as the engine
    # started, before any conversation (the model library's price table). The library is told to use its own copy.
    assert stack()["services"]["komet-engine"]["environment"]["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
