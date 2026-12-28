# Troubleshooting, and how to undo

Find what you see. Do the first thing first, and one thing at a time.

`komet-hub.sh` on this page means `~/Komet/app/scripts/hub/komet-hub.sh`. To type the short form, enter this once in each terminal window:

```bash
alias komet-hub.sh=~/Komet/app/scripts/hub/komet-hub.sh
```

**Not sure? Start with `komet-hub.sh check`.** It looks at every part of KOMET and says what to type for each that is wrong. It changes nothing.

**Asking for help:** [open an issue](https://github.com/noxwavez/Komet/issues). Settings, Support in KOMET copies the details that help. Never send a recovery key, a
password, a backup or the file `komet-hub.env`.

**Starting the laptop**

- [No menu, the laptop starts Windows](#no-menu-the-laptop-starts-windows)
- [Windows is not in the menu](#windows-is-not-in-the-menu)
- [BitLocker asks for its key](#bitlocker-asks-for-its-key)
- [Blue screen after the storage mode was changed](#blue-screen-after-the-storage-mode-was-changed)
- [Windows always starts in Safe Mode](#windows-always-starts-in-safe-mode)
- [The clock is wrong in Windows](#the-clock-is-wrong-in-windows)

**Installing CachyOS**

- [Windows does not give enough space](#windows-does-not-give-enough-space)
- [The script stops: errors in the file system](#the-script-stops-errors-in-the-file-system)
- [The stick does not start](#the-stick-does-not-start)
- [The installer does not see the disk](#the-installer-does-not-see-the-disk)
- [The installer stops with an error](#the-installer-stops-with-an-error)

**CachyOS and KOMET**

- [Black screen, or no NVIDIA driver](#black-screen-or-no-nvidia-driver)
- [pacman downloads very slowly, or stops with an error](#pacman-downloads-very-slowly-or-stops-with-an-error)
- [Docker says permission denied, or does not answer](#docker-says-permission-denied-or-does-not-answer)
- [No graphics card in containers](#no-graphics-card-in-containers)
- [The model download broke off](#the-model-download-broke-off)
- [KOMET's page does not answer](#komets-page-does-not-answer)
- [Tailscale, or the phone](#tailscale-or-the-phone)

**Using KOMET**

- [Answers are slow](#answers-are-slow)
- [A model does not fit, or does not start](#a-model-does-not-fit-or-does-not-start)
- [Adding a model](#adding-a-model)
- [Dictation does not work](#dictation-does-not-work)
- [KOMET says that it has no internet](#komet-says-that-it-has-no-internet)
- [I forgot my KOMET login](#i-forgot-my-komet-login)
- [An update failed](#an-update-failed)
- [KOMET stopped in the middle of its work](#komet-stopped-in-the-middle-of-its-work)
- [The disk is full](#the-disk-is-full)

**Undo**

- [Remove KOMET](#remove-komet)
- [Remove CachyOS and give Windows its space back](#remove-cachyos-and-give-windows-its-space-back)
- [Get Windows back when it does not start at all](#get-windows-back-when-it-does-not-start-at-all)

## Starting the laptop

### No menu, the laptop starts Windows

Cause: the BIOS has Windows first. A Windows update can do that.

1. Restart, **F12**. If there is an entry "Limine" or "CachyOS", choose it. If it starts, only the order is wrong: **F2**, look for the
   boot sequence, and move that entry to the top.
2. No such entry: start from the CachyOS stick and follow [CachyOS' recovery page](https://wiki.cachyos.org/features/cachyos_recovery/). Your CachyOS is still there. Do not install it again.

### Windows is not in the menu

1. In CachyOS: `sudo limine-scan`, choose Windows, restart ([CachyOS](https://wiki.cachyos.org/installation/installation_on_root/)).
2. Windows can always be started with **F12**, "Windows Boot Manager". If it does, it is whole; only the menu's line is missing.

### BitLocker asks for its key

Cause: BitLocker watches how the laptop starts. The BIOS changes of this guide, and later an update of Limine when Windows is started
through it, are such changes ([Microsoft's page](https://learn.microsoft.com/en-us/windows/security/operating-system-security/data-protection/bitlocker/faq); not tried with KOMET).

1. Type the recovery key: https://aka.ms/myrecoverykey from another device, or your IT department. Compare the Key ID on the screen.
2. **If you paused BitLocker**, turn it on again when all of this is done: Secure Boot and storage mode changed, CachyOS installed, stick
   pulled out. Start Windows the way you will always start it, then in an administrator's PowerShell: `Resume-BitLocker -MountPoint C:`.
   Do this soon; paused, the disk is not protected.
3. **If it asks again and again:** start Windows with **F12**, "Windows Boot Manager", instead of through Limine, and do step 2 from there. Limine
   is then no part of Windows' start. Other people report that this helps.
4. **If you do not want to deal with it:** turn BitLocker off in Windows. The disk is then readable for anyone who has the laptop.

Without the recovery key nobody can open the disk, not Dell and not Microsoft.

### Blue screen after the storage mode was changed

"INACCESSIBLE BOOT DEVICE": Windows did not go through Safe Mode. **F2**, "SATA/NVMe Operation", back to "RAID On". Windows starts as before.
Then do [Step 5](../README.md#step-5-change-two-bios-settings) again, in its order.

### Windows always starts in Safe Mode

1. Double-click "KOMET - back to normal start" on the desktop. Or in an administrator window: `bcdedit /deletevalue "{current}" safeboot`, restart.
2. You cannot sign in: on the sign-in page hold **Shift** and choose Restart. "Troubleshoot", "Advanced options", "Command Prompt". There:
   `bcdedit /deletevalue {default} safeboot`, then restart. With BitLocker it may ask for the recovery key.

### The clock is wrong in Windows

Linux keeps the laptop's clock in world time, Windows in local time. In an administrator window in Windows (from CachyOS' page):

```
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\TimeZoneInformation" /v RealTimeIsUniversal /t REG_DWORD /d 1 /f
```

Back: the same path with `reg delete ... /v RealTimeIsUniversal /f`.

## Installing CachyOS

### Windows does not give enough space

Windows cannot move some of its own files. Do these in order, and try to shrink again after each restart:

1. Turn hibernation off. Administrator window: `powercfg /hibernate off`.
2. Empty the Recycle Bin.
3. Type `advanced system settings` in the Start menu. **System Protection**: turn it off for C: for now. **Advanced**, **Performance**, **Settings**,
   **Advanced**, **Virtual memory**: choose **No paging file**.
4. Restart and shrink. Afterwards turn both on again.

If it stays below 200 GB, stop there; nothing is lost. Do not force it with another maker's partitioning program.
More: [Microsoft](https://learn.microsoft.com/en-us/windows-server/storage/disk-management/shrink-a-basic-volume).

### The script stops: errors in the file system

Administrator window: `chkdsk C: /f`, answer yes, restart, let it finish, start the script again. If errors come back, the disk may be failing:
back up, and do not go on.

### The stick does not start

- Secure Boot is still on: **F2**, turn it off.
- It is not in the **F12** menu: another USB port, directly at the laptop. Write it again, or take another stick.

### The installer does not see the disk

The storage mode is still RAID. Close the installer, pull the stick out, start Windows, do [Step 5](../README.md#step-5-change-two-bios-settings).

### The installer stops with an error

"Failed to run pacstrap" or an invalid signature was [reported with release 261123](https://discuss.cachyos.org/t/unable-to-install-cachyos-with-261123-iso-various-error-messages/39736). Restart from the stick, check the network and that the
clock is right, take a newer installer if it offers one, and try again. **The two partitions of the first try are there now**: in "Manual partitioning"
delete only those two (4 GB fat32 and the big btrfs), never the ntfs one, and make them again. Windows starts all the time with **F12**.

## CachyOS and KOMET

### Black screen, or no NVIDIA driver

1. Wait a minute; the first start after a driver change can take long.
2. **Ctrl+Alt+F3** gives a text sign-in. Then `sudo chwd -a`, and `sudo reboot`.
3. If that does not come either: in the Limine menu choose an earlier snapshot, if there are any ([CachyOS](https://wiki.cachyos.org/configuration/btrfs_snapshots/)), or start from the stick and use
   [the recovery page](https://wiki.cachyos.org/features/cachyos_recovery/).
4. `nvidia-smi` says "couldn't communicate with the driver" after an update: restart first. The kernel is new and the running one is old.

### pacman downloads very slowly, or stops with an error

Cause: one of the package servers is slow or behind. Let it finish, or press
Ctrl+C: nothing is installed then. `sudo cachyos-rate-mirrors` looks for faster servers ([CachyOS](https://wiki.cachyos.org/cachyos_basic/faq/)). Then start the script again.

### Docker says permission denied, or does not answer

- `id -nG` does not show `docker`: `sudo usermod -aG docker "$USER"`, then **restart the laptop**. Signing out is not always enough, because
  a part of your session keeps running with the old groups.
- `systemctl status docker` is not "active": `sudo systemctl enable --now docker.service`.

### No graphics card in containers

1. `nvidia-smi` works outside? If not, see "Black screen" above.
2. `sudo nvidia-ctk runtime configure --runtime=docker`, `sudo systemctl restart docker.service`.
3. `docker run --rm --gpus all ubuntu:24.04 nvidia-smi`. "could not select device driver" means that `nvidia-container-toolkit` is missing.
4. "Driver/library version mismatch": the driver was updated. Restart the laptop.

### The model download broke off

Start script 2 again, or type `bash ~/Komet-source/scripts/hub/komet-hub.sh install`. What has arrived is kept. Look at the free space: `df -h ~`.

### KOMET's page does not answer

1. `komet-hub.sh check` looks at every part and says what to type for each that is wrong. Nothing runs: `komet-hub.sh up`, wait a minute.
2. `komet-hub.sh logs` shows the last lines of all parts. `komet doctor` checks the setup.
3. After an update: `komet-hub.sh back` returns to the version before.
4. The address has to be http://localhost:3090/hub/ on the laptop itself, with `http`.

### Tailscale, or the phone

- `komet-hub.sh remote` says whether it is on, and what is missing.
- The phone does not find the address: is the Tailscale app **on**, with the **same account**? Is the laptop awake, in CachyOS?
- A certificate warning, or `remote on` refuses: both switches of https://login.tailscale.com/admin/dns must be on. A first certificate can
  take a minute; try again then.
- It worked for months and stopped: the device has to sign in again, `sudo tailscale up --operator=$USER`.

## Using KOMET

### Answers are slow

1. The first answer after a start waits for the model to load. That is normal.
2. A very long conversation is slow to read again, up to minutes. Start a new conversation for a new subject.
3. Read less at a time: `komet-hub.sh context 64k` (or `32k`).
4. Plug the charger in, and type `powerprofilesctl set performance`. It is louder. The way back is `powerprofilesctl set balanced`.
5. Close games and other programs that use the graphics card. `nvidia-smi` lists them.
6. You use another model? One that does not fit on the card runs partly on the processor. Go back to KOMET's own: `komet-hub.sh model own`.

What is normal on the tested laptop: [PERFORMANCE.md](PERFORMANCE.md).

### A model does not fit, or does not start

"Out of memory", or KOMET says that the model did not answer:

1. Close other programs that use the graphics card, then `komet-hub.sh down` and `komet-hub.sh up`.
2. Make the context smaller: `komet-hub.sh context 64k`.
3. Go back to the model KOMET was tested with: `komet-hub.sh model own`.
4. If it still does not start, `komet-hub.sh model plain` goes without the drafting file. `komet-hub.sh model` brings it back.

### Adding a model

At the laptop, as an administrator: **Settings**, **Advanced**, **Models**. Type a name, like `gpt-oss:20b` from [Ollama's library](https://ollama.com/library), or
`hf.co/user/repo:quant` for a GGUF file at Hugging Face. **Look it up** shows the size before anything is downloaded.

![Settings, Advanced: the model gpt-oss:20b was looked up. The page says how large it is and how much room the disk has, with the buttons Download and Not now.](images/komet-settings-models-add.png)

- **Advanced is not there:** you are not an administrator, or you are on another device.
- **The page says that the switches are off:** `komet-hub.sh switches on`.
- **It is refused:** KOMET needs a model that can use tools and read 32K tokens or more. The model's page says so ("tools", "context").
- **It works badly:** KOMET was tested with its own model only. Smaller models often fail at longer work. `komet-hub.sh model own` is the way back.
- **An old conversation is not continued:** it may be longer than the new model can read. Choose a model that reads as much, or start a new conversation.
- A backup holds no models. KOMET fetches the chosen one again when it is missing.
- In a terminal: `komet-hub.sh model use <name>` works with a model that is on the laptop already.

### Dictation does not work

- No microphone in the message box: see **Settings, Dictation**. The button can be switched off there, and **Try it** tests it without sending anything.
- It needs a microphone that the browser may use. Allow it when the page asks. In System Settings, **Sound**, see which microphone is chosen.
- Use http://localhost:3090/hub/ or the https address of Tailscale. Browsers give no microphone to other addresses.
- It understands English only. Names are often wrong, so read the text before you send it.

### KOMET says that it has no internet

It is off at first. `komet-hub.sh internet on`, then start a **new** conversation; an open one keeps what it was told. For pages that need a real
browser, also `komet-hub.sh browser on`. KOMET cannot reach your home network or this laptop's other programs. That is on purpose.

### I forgot my KOMET login

At the laptop:

```bash
~/Komet/app/scripts/hub/komet-hub.sh account list               # the names
~/Komet/app/scripts/hub/komet-hub.sh account password <name>    # a new password; nothing is shown while you type
```

Your conversations stay. A forgotten **backup** or **encryption** passphrase cannot be replaced.

### An update failed

1. The old version is put back and started by itself. Read the last lines: they say what went wrong.
2. "KOMET is working": wait for the answer or press Stop, then update again.
3. "It has changes": somebody edited files in `~/Komet/app`. `git -C ~/Komet/app status` lists them. Put them back, then update again.
4. No internet, or a download broke off: try again later. Nothing was lost.
5. The new version runs, but something is worse: `komet-hub.sh back`.

### KOMET stopped in the middle of its work

- "KOMET was cut off a moment ago and is opening this conversation again": wait a minute, then send your message again.
- "Stopped on an error" under an answer: press **Try again** there.
- It stops after a number of steps. Write `go on`.
- It says that a program works, and it does not? Tell it what you saw, with the exact message.
- It is stuck: press **Stop**, and say in one sentence what you want. If the conversation is long, start a new one.

### The disk is full

`komet-hub.sh check` says how much is free. Large things in `~/Komet`: models you added (Settings, Advanced), and old backups in `~/Komet/backups`. After several
updates, `docker builder prune` frees Docker's old build steps, those of other programs too.


## Undo

### Remove KOMET

`~/Komet/app/scripts/hub/komet-hub.sh remove-everything` deletes KOMET and all of its files, **also your conversations and files**. It shows the
list of what goes and what stays first (`--list` shows only that), offers to move your saved files and backups to `~/KOMET-kept-<date>`, and does
nothing until you type `DELETE KOMET`. Docker, the driver, Tailscale and backups on other disks stay. The same is in KOMET's Settings, "Delete
everything", when the switches' service is on. At the end it names what could not be removed; the file `~/KOMET-removed-<date and time>.txt` keeps the list.

Was it cut off, or is something left? The program in `~/Komet` is gone by then, so get it once more and let it finish:
`git clone https://github.com/noxwavez/Komet ~/komet-again`, then `bash ~/komet-again/scripts/hub/komet-hub.sh remove-everything`, then delete `~/komet-again`.

### Remove CachyOS and give Windows its space back

This deletes CachyOS, KOMET and everything in them. It follows Microsoft's and CachyOS' pages; it was not tried.

1. Copy what you want to keep to another disk.
2. **F2**, boot sequence, "Windows Boot Manager" to the top. Restart and see that Windows starts **by itself, without the Limine menu**. Not before
   that go on. Have the BitLocker key at hand.
3. In Windows: right-click Start, "Disk Management". CachyOS' partitions are exactly two: one of **4 GB**, and one of the size you gave up, both
   without a drive letter. Compare with your photo of the installer's summary ([Step 7](../README.md#76-summary-check-this-before-you-press-install)).
4. Right-click each of the two, "Delete Volume". **Never** delete C:, the small "EFI System Partition", or a "Recovery Partition". Windows
   warns that it did not make these two; if it says anything else, stop.
5. Right-click C:, "Extend Volume", all of it. It is greyed out when the free space is not directly right of C:; then leave it as it is or
   make a drive D: of it.
6. If you turned them off: `powercfg /hibernate on`, Secure Boot on again with **F2**, BitLocker on again. An old entry "Limine" may stay in the
   **F12** menu; it does nothing. The storage mode can stay as it is.

### Get Windows back when it does not start at all

1. **F12**, "Windows Boot Manager".
2. **F2**: is the storage mode what it was when Windows last started?
3. The Windows recovery stick from Step 2, "Startup Repair".
4. Dell's own recovery: **F12**, look for "SupportAssist OS Recovery". It can repair, and it can also reset the laptop, which deletes your files: read each question.
5. Your backup.
