# komet-engine: the agent engine (the OpenHands agent server, by digest, unchanged) with the tools KOMET's agent
# uses in its workspace already installed, so that it needs no internet for tests, tables, charts and documents.
# The server is its own program in the image; these packages go to the workspace's Python and do not touch it.
FROM ghcr.io/openhands/agent-server@sha256:5c02fecb081d323a4b1969e681d74debaf3484ebf23f603bae2af5c8b2e096c6
USER root
# The pages behind the hub's document preview (komet/hub/preview.py): LibreOffice, without a screen, lays a document
# out as a PDF, and KOMET's own docpages.py (below) turns its first pages into pictures. Carlito, Caladea and
# Liberation have the widths of the fonts Word documents ask for, so lines break where they do there. Not pinned by
# version: Debian keeps only the newest build of a package in a release, so a line pinned today stops building at
# LibreOffice's next security update. The release is the base image's; every package this step adds is written with
# its version into /opt/komet-office-versions.txt in the image, and the ones asked for are recorded in versions.lock
# (engine_office). No Java, no recommended extras, no screen parts (the -nogui packages).
RUN dpkg-query -W -f '${Package}\n' > /tmp/komet-had.txt \
    && apt-get update \
    && apt-get install -y --no-install-recommends libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
       fonts-liberation2 fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/* \
    && dpkg-query -W -f '${Package} ${Version}\n' | awk 'NR == FNR { had[$1]; next } !($1 in had)' /tmp/komet-had.txt - > /opt/komet-office-versions.txt \
    && rm /tmp/komet-had.txt && grep -q '^libreoffice-core-nogui ' /opt/komet-office-versions.txt
# KOMET's guard: the engine runs it before every step of the agent (komet/hub/agent.py HOOKS). Not the agent's to change.
COPY --chown=root:root --chmod=0555 services/komet-engine/guard.py /opt/komet/guard.py
# A file this conversation wrote may be written anew with the editor's `create` (asked by guard.py before that step).
COPY --chown=root:root --chmod=0555 services/komet-engine/anew.py /opt/komet/anew.py
# The editor's steps with a file's short name, which the engine's own editor refuses (called by guard.py).
COPY --chown=root:root --chmod=0555 services/komet-engine/shortname.py /opt/komet/shortname.py
# `remember "<sentence>"`: how the agent asks KOMET to keep a note for later conversations (komet/hub/memory.py).
COPY --chown=root:root --chmod=0555 services/komet-engine/remember /usr/local/bin/remember
# `brain "<words>"`: how the agent looks into what KOMET keeps about the conversation's project (komet/hub/brain.py). Only reads.
COPY --chown=root:root --chmod=0555 services/komet-engine/brain /usr/local/bin/brain
# The reader behind the hub's document preview: what a docx, xlsx, pptx, odt, ods, odp or pdf says, as text (komet/hub/preview.py).
COPY --chown=root:root --chmod=0555 services/komet-engine/doctext.py /opt/komet/doctext.py
# The same for its layout: the first pages of a document as pictures, or all of it as a PDF (komet/hub/preview.py,
# komet/hub/engine.py), and what looks at a document before that: is it what its name says, does it carry macros?
COPY --chown=root:root --chmod=0555 services/komet-engine/docpages.py /opt/komet/docpages.py
COPY --chown=root:root --chmod=0555 services/komet-engine/docsniff.py /opt/komet/docsniff.py
# LibreOffice for the agent's own commands, under both its names, found before /usr/bin's: see the file for why.
COPY --chown=root:root --chmod=0555 services/komet-engine/soffice /usr/local/bin/soffice
COPY --chown=root:root --chmod=0555 services/komet-engine/soffice /usr/local/bin/libreoffice
# The engine's own browser (Chromium, for the agent's browser tools when `komet-hub.sh browser on`) is told by policy
# to make no calls of its own: no updates, no account, no suggestions, no extensions. What still came on the laptop
# is refused by name at KOMET's proxy (services/komet-egress/proxy.py, UNASKED). 0555, not 0444: the folders made on
# the way get the same mode, and the engine's user must be able to enter them (seen: with 0444 the file was not read).
COPY --chown=root:root --chmod=0555 services/komet-engine/browser-policy.json /etc/chromium/policies/managed/komet.json
# KOMET's hand on the engine's one browser: which conversation holds it (asked by guard.py before a browser step), and
# the live feed of what it shows, for the hub's Browser tab (komet/hub/engine.py, komet/hub/feed.py).
COPY --chown=root:root --chmod=0555 services/komet-engine/browsershot.py /opt/komet/browsershot.py
COPY --chown=root:root --chmod=0555 services/komet-engine/browserfeed.py /opt/komet/browserfeed.py
# Lists and deletes the files of conversations, for komet-core's clean-up and Flush (never the agent's tool)
COPY --chown=root:root --chmod=0555 services/komet-engine/sweep.py /opt/komet/sweep.py
# Fork chat: lays a copied conversation down with a folder of its own (komet/hub/engine.py, `fork`).
COPY --chown=root:root --chmod=0555 services/komet-engine/copychat.py /opt/komet/copychat.py
# `handoff <specialist> "<task>"`: how the agent asks KOMET to give a part of the work to a specialist, when the team is
# turned on (komet/hub/team.py). Like `remember` it only answers; the hub starts the specialist.
COPY --chown=root:root --chmod=0555 services/komet-engine/handoff /usr/local/bin/handoff
# `task-add "<when>" "<what>"`: how the agent asks KOMET for a task at a later time (komet/hub/tasks.py). It only prints
# a line the hub reads; when.py is the hub's own reader of "<when>", the one file in both images, so both refuse alike.
COPY --chown=root:root --chmod=0555 services/komet-engine/task-add /usr/local/bin/task-add
COPY --chown=root:root --chmod=0555 services/komet-core/komet/hub/when.py /opt/komet/when.py
# `web-search "<words>"`: how the agent searches the web, since search engines' own pages stop its browser with a captcha.
COPY --chown=root:root --chmod=0555 services/komet-engine/web-search /usr/local/bin/web-search
# `web-pictures "<words>" [how many]`: pictures from Wikimedia Commons as files in the current folder, for documents and answers.
COPY --chown=root:root --chmod=0555 services/komet-engine/web-pictures /usr/local/bin/web-pictures
# The two as tools the agent can call by name (komet/hub/engine.py `web_tools`).
COPY --chown=root:root --chmod=0555 services/komet-engine/webtools.py /opt/komet/webtools.py
# The tools a person adds in Settings, Tools: finds, installs and tries them, and stands between them and the agent (komet/hub/tools.py).
COPY --chown=root:root --chmod=0555 services/komet-engine/toolbox.py /opt/komet/toolbox.py
# `check-document <file>`: what a document really has, measured; KOMET looks at it before it is done (komet/hub/second.py).
COPY --chown=root:root --chmod=0555 services/komet-engine/check-document /usr/local/bin/check-document
# `make-document <text.md> <file.docx>`: a text as a laid-out Word or PDF file, in APA or MLA when asked, measured right after.
COPY --chown=root:root --chmod=0555 services/komet-engine/make-document /usr/local/bin/make-document
COPY services/komet-engine/requirements.txt /tmp/komet-engine-requirements.txt
RUN pip install --no-cache-dir --root-user-action=ignore -r /tmp/komet-engine-requirements.txt \
    && pip check && rm /tmp/komet-engine-requirements.txt
USER openhands
