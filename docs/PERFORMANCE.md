# How fast KOMET is

KOMET's model is Gemma 4 26B-A4B by Google (`gemma4:26b-a4b-it-qat`) since December 2026. It was measured on December 28, 2026, on the
tested laptop, a Dell Precision 7780 with an i9-13950HX, 128 GB memory and an NVIDIA RTX 4000 Ada with 12 GB. The cache was `q8_0`
and 2560 MB of the card were left free, as KOMET starts. The answers had up to 900 tokens, and the counts are the model server's own. These are a few runs on one computer: yours will differ.

Writing, in tokens per second, on average (a token is about three quarters of an English word):

| Context | Without the drafting file | With it, as KOMET starts |
|---|---|---|
| 32K | 49.7 (2 prompts) | not measured |
| 64K | 47.3 (2 prompts) | not measured |
| 128K, as KOMET starts | 44.0 | 50.9 (8 runs) |
| 256K | 35.6 | 44.2 (3 runs); 40.3 with a prompt of 41K tokens |

Reading: about 1850 tokens per second at 128K, and 1600 to 2200 at 256K.

## The context

The context is how much KOMET can read at a time, in tokens. KOMET starts with 128K.
`komet-hub.sh context 64k` (or `32k`) makes it smaller and faster, `256k` larger and slower.

KOMET asks Gemma to answer without thinking at length first: with it, hard tasks ran into the limit of one answer and ended with nothing.

## The drafting file

A second small file (0.5 GB) lets the model guess several words ahead. The model checks every guess, so its answers stay its own. It is fetched
with the model. `komet-hub.sh model plain` goes without it, `komet-hub.sh model` uses it again.

How much it helps depends on the text. With it, at 128K, in tokens per second:

| Kind of answer | Speed |
|---|---|
| Reasoning written out | 59 to 61 |
| Editing a file of 14K tokens | 51 to 55 |
| Code | 49 to 62 |
| Plain prose | 37 to 39; without the file 43 to 44, so prose is a bit slower with it |

## What the settings do

| Setting in `~/Komet/komet-hub.env` | At first | Meaning |
|---|---|---|
| `KOMET_KV_CACHE` | `q8_0` | What was read is kept at 8 bits. It takes half the room on the card |
| `KOMET_FIT_TARGET_MIB` | `2560` | Megabytes of the card left free. It is needed while a long context is read |
| `KOMET_CONVERSATION_RAM_MIB` | `8192`; `49152` with 96 GB memory or more | Memory for conversations that were read already, so that going back to one is quick |

The power profile matters too: `powerprofilesctl set performance` is faster and louder, `powerprofilesctl set balanced` is the way back.
