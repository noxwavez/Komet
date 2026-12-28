# Dictation: licenses and measurements

For Dictate, KOMET's speech input, which runs in the container `komet-stt`. The versions are the ones `versions.lock` pins.
Licenses are as the packages and model pages state them; this is a list, not legal advice.

## What is in the image `komet/stt`

| Part | Version | License | Note |
|---|---|---|---|
| Model `Systran/faster-whisper-small.en` | revision d1d751a5f8271d482d14ca55d9e2deeebbae577f | MIT | OpenAI Whisper small.en converted for CTranslate2; four files, each checked by SHA-256 at build |
| faster-whisper | 1.2.1 | MIT | carries the Silero voice-activity model (MIT) |
| CTranslate2 | 4.9.5 | MIT | the engine that runs the model |
| PyAV (`av`) | 18.1.1 | BSD-3-Clause | the wheel carries FFmpeg libraries, see below |
| tokenizers | 0.23.3 | Apache-2.0 | |
| onnxruntime | 1.32.0 | MIT | runs the voice-activity model |
| huggingface-hub | 2.8.0 | Apache-2.0 | a dependency of faster-whisper; offline in the container |
| numpy | 2.5.5 | BSD-3-Clause and others | |
| tqdm | as resolved | MPL-2.0 and MIT | a dependency of faster-whisper |
| fastapi, pydantic | 0.163.1, 2.14.3 | MIT | |
| uvicorn, starlette | 0.54.0, as resolved | BSD-3-Clause | |
| python-multipart | 0.0.37 | Apache-2.0 | |
| Python base image | python:3.12.12-slim-trixie | PSF and Debian's licences | |

## The GPL parts

The PyAV 18.1.1 wheel carries FFmpeg 8.1.3 libraries that report "LGPL version 3 or later", and next to them
libx264 and libx265 (GPL) and gnutls, gmp, nettle, opus, dav1d, vpx, SVT-AV1 and others. So the image holds GPL
parts. What follows from that for KOMET, and is checked by tests where a test can check it:

- The image is its own container, reached only over HTTP on an internal network. No KOMET code is linked with it.
- It is built on your own computer. KOMET's project does not publish the image, and no workflow builds it.
- Nothing of the engine or the decoder is in KOMET's repository or in KOMET's other images.
- If you give the built image to somebody else, the GPL's terms for those parts apply to you.

## Measured

On a Dell Precision 7780, on the processor. "Wrong words" is the word error rate, with 73 real sentences of one speaker from LibriSpeech.

| Model | Wrong words | Seconds a clip, middle | Memory |
|---|---|---|---|
| base.en | 9.3 % | 0.6 | 338 MB |
| small.en (used) | 5.4 % | 1.3 | 790 MB |
| large-v3-turbo | 3.0 % | 4.2 | 1,995 MB |

small.en makes about half the mistakes of the smaller models and still answers in a second or two. Most of its mistakes are names.
Not measured: accents, long dictation, a noisy room with a real microphone.
