# Parts by others, and their licenses

KOMET's own files are under the [MIT license](../LICENSE). The parts below are not in this repository. They are fetched by your computer when KOMET is
installed or a switch is turned on. The exact versions and checksums are in [versions.lock](../versions.lock). The licenses are as the
projects and model pages state them. This is a list, not legal advice.

## Fetched with every install

| Part | What for | License |
|---|---|---|
| [OpenHands agent server](https://github.com/OpenHands/software-agent-sdk) | The agent engine, a container image | MIT |
| [Ollama](https://github.com/ollama/ollama) | The model server, a container image | MIT |
| Gemma 4 26B-A4B by Google (`gemma4:26b-a4b-it-qat`) | The model | Apache-2.0 |
| Google's drafter, converted by Unsloth (`unsloth/gemma-4-26B-A4B-it-qat-GGUF`, one file) | The drafting file, meant to make answers faster | Apache-2.0 |
| Python, Debian slim image | Base of KOMET's own images | PSF; Debian's licenses |
| fastapi, pydantic, PyYAML, pypdf, python-docx, python-pptx, openpyxl, pytest and others | Python packages, in KOMET's images | MIT, BSD or Apache-2.0 |
| requests, pandas, matplotlib, pillow, beautifulsoup4, reportlab, pypdfium2 | The agent's tools | Apache-2.0, BSD, MIT, MIT-CMU, the Matplotlib license |
| LibreOffice (Debian's packages) | Document previews, in the engine's image | MPL-2.0; parts LGPL-3+, GPL-2+, Apache-2.0, MIT |
| Liberation, Carlito and Caladea fonts | Document previews | SIL OFL-1.1 |
| faster-whisper, CTranslate2, Whisper small.en and others | Dictation | MIT and others, with GPL parts: [SPEECH-INPUT-LICENCES.md](SPEECH-INPUT-LICENCES.md) |

Debian installs further packages with LibreOffice. Each has its license under `/usr/share/doc/<package>/copyright` in the image.

## Used from your system

| Part | What for | License |
|---|---|---|
| PyQt6 and PyQt6-WebEngine | KOMET's window (`desktop/komet_window.py`) imports them | **GPL-3.0**, or a commercial license of Riverbank Computing |
| Docker, git, curl, GnuPG, the NVIDIA driver and container toolkit, Tailscale | Installed with your system's package manager | Their own |

The window's own code is MIT. Together with PyQt6 it runs under the terms of the GPL-3.0. KOMET ships no copy of PyQt6, and without it the page opens in your browser.

## Models you add yourself

A model added in Settings, Advanced has the license its own page names. Some do not allow commercial use.

## Pictures in this repository

`docs/images/windows-disk-management.png` is from [Microsoft's windowsserverdocs](https://github.com/MicrosoftDocs/windowsserverdocs), under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), with fewer colors. The pictures of CachyOS' installer were made for this guide; CachyOS' name and artwork belong to its project.
