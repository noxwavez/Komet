# How KOMET is built

KOMET is a handful of containers on one computer, a page, a window and a terminal command. This page says which part
does what, what each may reach, and where your data is. Setup and daily use are in the [README](../README.md).

## The parts

```
your browser, KOMET's window, the komet command, your phone (optional)
        |
   komet-core            the gateway: page, accounts, conversations, projects, memory, tasks
        |
   komet-engine          the agent: a terminal, files, documents, a browser (optional)
     |        |
 model server  komet-egress
 (Ollama)      (internet,
                optional)
```

| Part | Where | What it does |
|---|---|---|
| Gateway | `services/komet-core` | Serves the page, checks who is signed in, keeps the lists. The only part that speaks to the agent |
| Agent engine | `services/komet-engine` | The OpenHands agent server with Python, office libraries and KOMET's guard added |
| Model server | `compose/docker-compose.hub.yml` | Ollama with the model on your graphics card |
| Internet proxy | `services/komet-egress` | The agent's only way out, when it is switched on |
| Dictation | `services/komet-stt` | Turns a recording into text, on the processor, English |
| Terminal command | `cli/komet.py` | `komet`: the same conversations from a terminal |
| Window | `desktop/komet_window.py` | The page without a browser around it |
| Control script | `scripts/hub/komet-hub.sh` | Install, update, switches, backup, remove |
| Versions | `versions.lock` | Every image, package and model, by exact version or checksum |

## Networks

- The page is published to this computer only (`127.0.0.1`, port 3090).
- The agent engine and the model server are not published at all. The gateway alone reaches the engine, with a key made
  at the first start.
- The engine has no route to the internet. With `internet on` it gets the address of KOMET's proxy, which lets a request
  through only to a public address on port 80 or 443. This computer, the home network and other containers are refused.
  `komet-hub.sh logs komet-egress` lists the hosts that were reached and what was refused.
- With `remote on`, Tailscale on this computer hands your own devices' requests to a second port of the gateway (3091), also
  published to this computer only. Tailscale's Funnel, which offers an address to the public internet, is refused.
  Tailscale's company sees which devices you have and when they connect, not what is said.

## Security, and its limits

- **Sign-in.** KOMET has accounts of its own. A password is kept as a hash. A sign-in made from outside is marked `remote`
  and can be ended; the password can be changed only at the computer.
- **Accounts** keep conversations, projects, memory and tasks apart. They all use the same engine, so they are not a wall
  between people who do not trust each other.
- **The guard** (`services/komet-engine/guard.py`) runs before each step of the agent. It refuses steps that touch another
  conversation's folder, delete outside the own folder, or work as the administrator. It reads the command's text, so
  it stops mistakes, not a determined program. What protects the computer is the container: no way out, no administrator
  rights, and none of your folders.
- **Web pages can mislead the agent.** With the internet on, something it reads could make it send out what is in the
  conversation. Turn it on when you need it.
- **The browser** has none of your sign-ins, cannot read this computer's files, and serves one conversation at a time.
  It is cleared before another conversation gets it.
- **Added tools.** Settings, Tools adds tools over the Model Context Protocol. `services/komet-engine/toolbox.py` fetches a package without
  running its install scripts and starts it shut in with Landlock: it sees its own folder and the folder of the conversation, and no key, no
  other conversation and no port of KOMET. Its own words and answers reach the model, so a tool is somebody else's program all the same.
- **Kontext.** `komet/hub/kontext.py` asks the loaded model one question in a fixed form: a person's idea in, a clearer prompt, the tools that
  fit, open questions and limits out. It can only name tools of a given list, has no tools itself, starts nothing and keeps nothing.
- **Switches in Settings.** The page itself runs nothing. It leaves a request in a file, and a small service of your own user
  (`scripts/hub/komet_switch.py`) compares it with a fixed list. Turning on the internet or the browser, and deleting KOMET,
  is asked again on the computer's own screen. Press Allow only for what you have just asked for.
- **Docker.** Your user is in the `docker` group. A program that runs as you can then do what an administrator can.

How to report a problem: [SECURITY.md](../SECURITY.md).

## Your data

Everything is in `~/Komet`:

| Folder or file | What is in it |
|---|---|
| `app` | The installed program. Only `install`, `update` and `back` change it |
| `data` | Accounts, conversations, projects, memory, tasks, settings, and the files of each conversation |
| `models` | The model files |
| `Outputs` | Files you opened or saved from KOMET's window. They are yours and are never overwritten once you changed them |
| `backups` | Backups, unless you chose another disk |
| `komet-hub.env` | The switches and the engine's key. Readable by you only. Do not share it |

Nothing is sent anywhere: no telemetry, and no look for new versions by itself.

**Files in a conversation** stay until you delete them, or until the time you choose in Settings, Files. **Deleting** removes
files; it does not overwrite the disk.

**Backups.** KOMET is stopped while one is made, so that all of it is of one moment. Each file is read back and compared
before the backup gets its name. With a passphrase the backup is encrypted with GnuPG; a `README.txt` in each says how to
open it without KOMET. The models are not in it. `restore` checks the whole backup first, says what it will replace, asks, and
backs up the present before it changes anything. `update` keeps a small copy of its own (`hub-*.tar`); that one is not encrypted.

## How some things behave

- **One model, one answer at a time.** Specialists are the same model with other instructions. A hand-off gives a part of the
  work its own context, not more speed. A task waits until nothing else is running.
- **Long conversations.** When the context is nearly full, KOMET summarizes the earlier part and goes on. Details can be lost;
  start a new conversation for a new subject.
- **Memory** is a list of short notes about you, on this computer. You see, add and delete them in the page.
- **Tasks** run only when they are allowed on this KOMET and by the account. A task that KOMET made itself waits for you to turn it on.
