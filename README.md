# KOMET

**Knowledge Orchestration, Models, Embeddings and Tools**

A private AI assistant that runs on your own laptop. No subscription, no cloud account, no telemetry.

![KOMET's page: on the left the projects, in the middle a question and KOMET's answer with a button that opens the finished Word document, on the right the terminal with the program KOMET ran.](docs/images/komet-terminal.png)

The pictures of KOMET on this page show made-up examples: the answers in them were written for the picture.

**On this page**

- [What is KOMET?](#what-is-komet)
- [Which AI models are in it?](#which-ai-models-are-in-it)
- [Security](#security)
- [What laptop do you need?](#what-laptop-do-you-need)
- [Downloads](#downloads)
- [Install KOMET](#install-komet)
  - [Step 1: What you need](#step-1-what-you-need)
  - [Step 2: Make a backup](#step-2-make-a-backup)
  - [Step 3: Get Windows ready](#step-3-get-windows-ready)
  - [Step 4: Make the USB stick](#step-4-make-the-usb-stick)
  - [Step 5: Change two BIOS settings](#step-5-change-two-bios-settings)
  - [Step 6: Start from the stick](#step-6-start-from-the-stick)
  - [Step 7: Install CachyOS beside Windows](#step-7-install-cachyos-beside-windows)
  - [Step 8: Start CachyOS for the first time](#step-8-start-cachyos-for-the-first-time)
  - [Step 9: Install KOMET](#step-9-install-komet)
  - [Step 10: Sign in and try it](#step-10-sign-in-and-try-it)
  - [Step 11: KOMET on your phone (optional)](#step-11-komet-on-your-phone-optional)
- [Install on Ubuntu](#install-on-ubuntu)
- [Daily use](#daily-use)
- [Help](#help)
- [License](#license)

## What is KOMET?

KOMET stands for Knowledge Orchestration, Models, Embeddings and Tools. It is an assistant like the ones you know from the web, but the AI model runs on your own graphics card. You write to it,
it answers, and it can do work: it has a terminal, files and a browser of its own, and you can watch every step.

**What it can do**

- Answer questions and explain things.
- Write Word, Excel, PowerPoint and PDF files, and read yours.
- Write programs, run them and test them.
- Keep the files and conversations of one subject together in a project, with notes about what it learned.
- Turn your speech into text (English).
- Look things up on the internet, and do tasks at set times, if you turn these on.
- Work from its own window, a terminal (`komet`), or your phone.

![A project called Moving house, with its Brain: short pages about the move, the moving company and the neighbor, each with Edit, Lock and Delete.](docs/images/komet-project-brain.png)

**Private and local**

- The model, your conversations and your files stay on the laptop.
- KOMET's page answers on your laptop only. Your phone can reach it if you turn that on.
- The internet is off at first. Turn it on, and KOMET can open web pages; the sites it opens see that, as with any browser.

**Free**

KOMET works with Gemma 4 by Google, a free open model. You pay nothing to use KOMET. Other models can be added in Settings, Advanced.

**Good to know**

KOMET makes mistakes, as every AI does. Check what matters before you rely on it.

Small programs, documents and questions are what it does best. On hard programming tasks it can go in circles, or say that all tests passed when
one did not. Run the tests yourself.

## Which AI models are in it?

The models KOMET loads by default are made by US companies:

| Model | Maker | What for |
|---|---|---|
| Gemma 4 26B-A4B (`gemma4:26b-a4b-it-qat`), with its drafting file | Google. The drafting file was converted by Unsloth | Answers and work |
| Whisper small.en | OpenAI. The converted files are from Systran | Dictation |

This is about the models only. KOMET's other parts come from many countries and projects: [the list, with licenses](docs/THIRD-PARTY.md). Where a model comes from
does not make it safe. How KOMET is closed in, and what you turn on, matters more.

## Security

- **The internet is off at first.** Then nothing KOMET does in a conversation can reach the internet. Only the model server goes out, to download a model when KOMET
  is installed or you ask for one.
- **With the internet on, be careful.** Any AI model can be misled by something it reads, or make a mistake, and send out what is in the conversation. Turn it on only
  when you need it, and turn it off again. Keep sensitive information and work information out of those conversations.
- **Is it a laptop of your employer or of the government?** Ask the security or IT office first, before you install anything.
- **Models you add under Advanced come from others.** Check who made them.

More about it: [Security, and its limits](docs/ARCHITECTURE.md#security-and-its-limits).

## What laptop do you need?

**KOMET was built and tested on one laptop only:** a Dell Precision 7780 with an Intel i9-13950HX, 128 GB of memory and an NVIDIA
RTX 4000 Ada with 12 GB. The full installation, with Windows kept, was done once on it, by hand. The scripts and this guide have
**not been tried on a second laptop yet.**

For another laptop, this is what we know:

| Part | What KOMET needs | What is not known |
|---|---|---|
| Graphics card | NVIDIA, 12 GB of its own memory. AMD and Intel cards do not work | How it runs on other NVIDIA cards |
| Memory | 128 GB is tested. The model is 15 GB, and more is needed to work with it | Whether 64 GB is enough. The script lets you try |
| Disk | 200 GB free for CachyOS and KOMET. 400 GB is better | |
| System | CachyOS, a Linux system. It can live beside Windows | [Ubuntu](#install-on-ubuntu) has steps, not yet done on a real laptop. Other Linux systems were not tried. KOMET does not run in Windows |
| BIOS | The names in this guide are Dell's | On other brands the keys and names differ |

Both scripts look at your laptop first and tell you what does not fit. They change nothing while they look.

## Downloads

| What | Link | How to get it |
|---|---|---|
| KOMET setup files, for Windows | [Download the ZIP](https://github.com/noxwavez/Komet/archive/refs/heads/main.zip) | Click it. Or, at the top of this page: green button **Code**, then **Download ZIP** |
| Script 1, prepares Windows | [setup/windows/1-Prepare-Windows.cmd](setup/windows/1-Prepare-Windows.cmd) | It is in the ZIP. It needs the file beside it, so take the ZIP |
| CachyOS, the Linux system (3.2 GB) | [cachyos.org/download](https://cachyos.org/download/) | Script 1 downloads and checks it for you. By hand: **Desktop** edition |
| Script 2, installs KOMET | [setup/linux/2-install-komet.sh](setup/linux/2-install-komet.sh) | You get it in Step 9, with one line in the terminal |

You need no GitHub account.

**You already have CachyOS?** Go to [Step 9](#step-9-install-komet).

**You already have Ubuntu?** Go to [Install on Ubuntu](#install-on-ubuntu).

# Install KOMET

Read all steps once before you begin. Open this page **on your phone** too, because the laptop restarts several times.
You can stop after every step and go on another day.

**The risks, in plain words**

- You divide the laptop's only disk. This goes well nearly always, not always. **Without a backup you can lose everything.**
- In CachyOS' installer, **"Erase disk" deletes Windows and all your files.** No script can prevent that. Step 7 shows what to choose.
- If Windows is encrypted with BitLocker, it can ask for its recovery key. **Without that key your files are lost.**
- Secure Boot is turned off. That removes one protection against somebody who has the laptop in his hands.
- Is it your employer's laptop? Ask the IT department first. It may be forbidden, and it can lock you out.

**What the scripts never do:** delete or format a partition of the laptop's disk, skip a question, or save a password or a recovery
key. Only the word `yes` is a yes. They stop at the first error.

**What was tried**

| Part | State |
|---|---|
| The whole way, by hand | Done once, on the Dell Precision 7780. BitLocker was off there |
| CachyOS' installer, Step 7 | Gone through in a virtual machine up to the summary. The pictures are from there |
| Script 1 (Windows) | Tested piece by piece, also on a Windows test computer. Not yet run on a real laptop from start to end |
| Script 2 (CachyOS) | Tested with stand-ins for the hardware. Not yet run on a fresh laptop from start to end |
| BitLocker, and removing CachyOS again | Not tried. The text follows Microsoft's and CachyOS' pages |

## Step 1: What you need

**What to do.** Put these in front of you:

- [ ] The laptop, with its **charger**, and Wi-Fi.
- [ ] A **USB stick** of 8 GB or more. Everything on it is erased.
- [ ] A **second disk** or another place outside the laptop, for the backup.
- [ ] Your Windows **password**. The PIN is not enough.
- [ ] Your **BitLocker recovery key**, if Windows is encrypted: [aka.ms/myrecoverykey](https://aka.ms/myrecoverykey), or your IT department. Have it on paper.
- [ ] Your phone, with this page open.
- [ ] Time. About 23 GB are downloaded, 15 GB of them the model. At the 16 to 82 MB a second of the tested laptop's Wi-Fi, the model takes 3 to 16 minutes.

Look at the free space: open File Explorer, **This PC**, and read what drive C: says.

**What you should see.** At least 250 GB free. 450 GB is better.

**If it goes wrong.** Less is free? Move videos and photos to another disk and empty the Recycle Bin first.

## Step 2: Make a backup

**What to do**

1. Copy everything you cannot lose to the second disk.
2. Open a few files **from there**, to see that the copy works.
3. Recommended: make a Windows recovery stick, on another stick than the one for CachyOS. Type `recovery drive` in the Start menu.

**What you should see.** Your files open from the second disk while it is the only place you look at.

**If it goes wrong.** A file does not open? Copy it again. Do not go on without a backup that works.

## Step 3: Get Windows ready

Script 1 does this step and Step 4, and guides you through Step 5. It explains each change and waits for your `yes`.

**What to do**

1. Download the [ZIP](https://github.com/noxwavez/Komet/archive/refs/heads/main.zip).
2. Right-click it, **Extract All**. Do not start anything inside the ZIP itself.
3. Open the new folder, then `setup`, then `windows`. Double-click **1-Prepare-Windows.cmd**.
4. A blue window says that Windows protected your PC? Click **More info**, then **Run anyway**. Then Windows asks whether the program may
   make changes: **Yes**.
5. Type **1**, "only look". It shows a table and changes nothing.
6. Start it again and type **2**, the dry run. You see every step without a change.
7. Start it again and type **3**. Now it does the work, in this order: backup question, BitLocker, Fast Startup off, free space for CachyOS.
   For the space, choose 400 GB if you can. 200 GB is the least.

**What you should see.** In the table, green is fine, yellow is worth reading, red means stop. After the free space, Windows' **Disk
Management** (right-click Start) shows a black bar, **Unallocated**, of the size you chose. Leave it empty.

![Windows' Disk Management. Below, each disk is a row of boxes. Unallocated space has a black bar, partitions have a blue one.](docs/images/windows-disk-management.png)

<sub>An example from Microsoft, not this laptop. Picture: [Microsoft, windowsserverdocs](https://github.com/MicrosoftDocs/windowsserverdocs), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), colors reduced.</sub>

Write down two numbers: the size of C: now, and the size of the unallocated space.

**If it goes wrong**

- Windows offers too little space: [Windows does not give enough space](docs/TROUBLESHOOTING.md#windows-does-not-give-enough-space).
- The script talks about errors on the disk: [The script stops: errors in the file system](docs/TROUBLESHOOTING.md#the-script-stops-errors-in-the-file-system).
- You closed the window? Start it again. It goes on where it was.

<details>
<summary><b>The same by hand, without the script</b></summary>

"Administrator window" means: right-click Start, **Terminal (Admin)**.

**BitLocker**

1. Administrator window: `manage-bde -status C:`. If it says "Fully Decrypted", BitLocker is off and you are done here.
2. Find the recovery key ([Microsoft's page](https://support.microsoft.com/en-us/windows/security/encryption/find-your-bitlocker-recovery-key))
   and write it on paper. `manage-bde -protectors -get C:` shows the Key ID to compare. Careful, it also shows the key.
3. Pause BitLocker: `Suspend-BitLocker -MountPoint C: -RebootCount 0`. While it is paused, the disk is not protected.
   Turning BitLocker off in Settings is simpler, but then anybody who has the laptop can read the disk.

**Fast Startup off**

Administrator window: `powercfg /hibernate off`. The way back is `powercfg /hibernate on`. With Fast Startup, Windows does not
really close its disk when it shuts down.

**Free space**

1. Restart once. Right-click Start, **Disk Management**.
2. Right-click the big partition **C:**, **Shrink Volume**.
3. Enter the amount in MB: `409600` for 400 GB, `204800` for 200 GB. Click **Shrink**.
4. Leave the black "Unallocated" bar as it is. Make no drive of it. Delete nothing.

</details>

## Step 4: Make the USB stick

**What to do**

1. Unplug every other USB disk, also the one with your backup. Plug in the stick.
2. Script 1 goes on by itself: it downloads CachyOS, compares the file with the checksum from two of CachyOS' servers, and shows the stick
   it found.
3. Check the name and size. Type the stick's name when it asks. Then wait until it has written the stick and read it back.

**What you should see.** The script says that the stick is written and checked. Windows may say that the stick must be formatted:
answer **no**. Windows cannot read it, but the laptop can start from it.

**If it goes wrong**

- The script does not list your stick: some fast sticks call themselves a fixed disk. Use another stick, or Rufus, below.
- The download or the writing broke off: start the script again with the same stick.

<details>
<summary><b>The same by hand, with Rufus</b></summary>

1. Open [cachyos.org/download](https://cachyos.org/download/) and download the **Desktop** edition and the `.sha256` file beside it.
2. PowerShell, in the Downloads folder: `Get-FileHash .\cachyos-desktop-linux-<release>.iso`. The long number must be the one in the `.sha256` file.
   For release 261123, which this guide was made with, it is `bb9d4c4091ef6445e78f1a67052d9d3f22bdff2608f3b2e226bac99bb0b708ec`.
   If it differs, delete the file and download it again.
3. Download [Rufus](https://rufus.ie). Choose the stick, check its name and size, choose the ISO, press Start. If Rufus asks how to write, take **DD image**.

</details>

## Step 5: Change two BIOS settings

The BIOS is the laptop's own setup. You open it with **F2** while the laptop starts.

### The storage mode

Dell delivers the laptop in RAID mode. CachyOS' installer may not see the disk then. **The order below matters:** Windows has to start once
in Safe Mode, or it stops with a blue screen.

**What to do**

1. Script 1 tells you whether the mode has to change. If it says "AHCI/NVMe already", go to Secure Boot.
2. Press **Windows+L** and sign in once with your **password**, not the PIN. In Safe Mode the PIN often does not work.
3. Take a photo of the script's page. Then answer `yes`. The laptop restarts.
4. Press **F2** again and again as soon as the screen goes dark, until the BIOS opens.
5. Look for **Storage**, then **SATA/NVMe Operation**. Change **RAID On** to **AHCI/NVMe**. Apply, then exit.
6. Windows starts in Safe Mode, with black corners. Sign in with your password.
7. Double-click **KOMET - back to normal start** on the desktop. The laptop restarts as usual.
8. Start script 1 again. It says whether it worked, and shows the last page: what to press next.

**What you should see.** Windows starts as always, and the script calls the storage mode AHCI/NVMe.

### Secure Boot

**What to do**

1. Restart and press **F2** again and again.
2. Look for **Secure Boot**. It may be inside **Boot Configuration**. Turn **Enable Secure Boot** off. Apply, then exit.

**What you should see.** Windows still starts. If it asks for the BitLocker key, type it.

**If it goes wrong**

- Blue screen: [Blue screen after the storage mode was changed](docs/TROUBLESHOOTING.md#blue-screen-after-the-storage-mode-was-changed).
- Only Safe Mode comes: [Windows always starts in Safe Mode](docs/TROUBLESHOOTING.md#windows-always-starts-in-safe-mode).
- A blue page wants a key: [BitLocker asks for its key](docs/TROUBLESHOOTING.md#bitlocker-asks-for-its-key).

<details>
<summary><b>The storage mode by hand, without the script</b></summary>

1. Device Manager, **Storage controllers**. An entry with "RST" or "VMD" means RAID. Only "Standard NVM Express Controller" means that
   nothing has to change.
2. BitLocker must be off or paused. Sign in once with your password (Windows+L).
3. Administrator window: `bcdedit /set "{current}" safeboot minimal`, then restart.
4. **F2**, change the mode as above. Windows starts in Safe Mode.
5. Administrator window: `bcdedit /deletevalue "{current}" safeboot`, then restart.

Dell describes [this way](https://www.dell.com/support/kbdoc/en-us/000143245/nvme-ssd-guide-sizes-setup-troubleshooting-and-faqs), and on
[another page](https://www.dell.com/support/kbdoc/en-us/000216532/changing-the-storage-controller-mode-causes-windows-blue-screen-with-inaccessible-boot-device-error)
advises to install Windows anew instead. One more reason for the backup.

</details>

## Step 6: Start from the stick

**What to do**

1. Leave the stick and the charger in. Restart and press **F12** again and again.
2. A list opens. Under the UEFI entries choose the **USB stick**.
3. A menu of the stick appears. Take the first entry, or wait. Text runs over the screen for up to a minute or two.
4. A desktop appears. Connect to your Wi-Fi: the network symbol is at the bottom right.

**What you should see.** The window **CachyOS Hello**. This desktop runs from the stick. Your disk is still untouched.

![The desktop of the CachyOS stick with the window CachyOS Hello. The button Launch installer is at the bottom, in the middle.](docs/images/cachyos-1-hello.png)

**If it goes wrong**

- The stick is not in the list, or does not start: [The stick does not start](docs/TROUBLESHOOTING.md#the-stick-does-not-start).
- You want to stop: pull the stick out and restart. Windows starts as before.

## Step 7: Install CachyOS beside Windows

You do this part yourself, because only the installer sees your disk. Take your time. **Nothing is written to the disk until you
press Install and then Install Now.** The bar at the bottom shows where you are.

Click **Launch installer**. If it says that a newer installer is available, take it. A newer one can look a little different: then go by what a
page means, not by the exact word.

### 7.1 Welcome, Location, Keyboard

Choose your language, your region and zone, and your keyboard. On the Keyboard page, type the special characters of your password into **Type here
to test your keyboard**. Press **Next** after each page.

### 7.2 Bootloader

Leave **Limine**. It is chosen already. It is the menu that later asks: CachyOS or Windows?

![The page Bootloader with four entries. Limine is selected.](docs/images/cachyos-2-bootloader.png)

### 7.3 Partitions: the page that matters

1. **Select storage device**: the laptop's own disk, with about its full size (1 or 2 TB, for example). Not the USB stick.
2. Look at the bar **Current**. You should see the big **NTFS** partition, which is Windows, and gray **Free Space** of the size you made in Step 3.
3. Choose **Manual partitioning**. Press **Next**.

![The page Partitions with four choices. Manual partitioning, the last one, is selected. The bar below shows Windows and the free space.](docs/images/cachyos-3-partitions.png)

| Never choose | Because |
|---|---|
| **Erase disk** | It deletes Windows and all your files |
| **Replace a partition** | One wrong click replaces Windows |
| **Install alongside** | It shrinks Windows once more. You have made the space already |
| **New Partition Table** (next page) | The same as erasing everything |
| **Delete** or **Edit** on a line that was there before | These are Windows' parts, also the small ones |

Now you see a list. You work only in the line **Free Space**.

![The list of partitions: four of Windows, and between them a line Free Space. The button Create is below on the right.](docs/images/cachyos-4-free-space.png)

**The first partition, for starting**

1. Click the line **Free Space**, then **Create**.
2. **Size:** `4096` MiB.
3. **File System:** `fat32`.
4. **Mount Point:** open the list with the small arrow and choose `/boot`. Do not type it: the field completes words by itself and can turn it into something else.
5. **Flags:** tick **boot**.
6. Press **OK**.

![The window Create a Partition: size 4096 MiB, file system fat32, mount point /boot, flag boot ticked.](docs/images/cachyos-5-create-boot.png)

**The second partition, for everything else**

1. Click the line **Free Space** that is left, then **Create**.
2. **Size:** leave it. It is all that remains.
3. **File System:** `btrfs`.
4. **Mount Point:** choose `/` from the list. That is one slash, the first entry.
5. **Encrypt:** decide with the table below. If you tick it, type the passphrase twice.
6. Flags: none. Press **OK**.

![The window Create a Partition: file system btrfs, mount point a single slash, no flags. Encrypt is not ticked.](docs/images/cachyos-6-create-root.png)

| | With **Encrypt** | Without |
|---|---|---|
| Somebody steals the laptop | They cannot read KOMET's conversations and files | They can read everything |
| Every start | You type a passphrase first | Nothing extra |
| You forget the passphrase | **Everything in CachyOS is lost for good** | |
| The laptop restarts while you are away | It waits for you, and your phone cannot reach KOMET | KOMET comes back by itself |

Take it if the laptop leaves your home. Write the passphrase on paper.

![The same window with Encrypt ticked: two fields for the passphrase have appeared.](docs/images/cachyos-6b-encrypt.png)

The list now has **two** lines called **New Partition**. Everything else is as before.

![The list with two new lines: FAT32 at /boot with 4 GiB, and Btrfs at / with the rest. Windows' four lines are unchanged.](docs/images/cachyos-7-two-new.png)

Press **Next**.

- "**Boot partition not encrypted**" appears when you chose Encrypt. That is expected. Press **OK**.
- "**EFI system partition configured incorrectly**" is not expected. Press **Back** and compare the first partition with the list above.

### 7.4 Desktop and Packages

**Desktop:** leave **Plasma Desktop**. KOMET's window was tried with that one. **Packages:** change nothing.

### 7.5 Users

- **What is your name?** Any name.
- **What name do you want to use to log in?** Small letters, no spaces.
- **What is the name of this computer?** Choose one that says nothing about you, like `laptop`. If you use KOMET on your phone later,
  this name becomes public.
- A password, twice. Leave **Use the same password for the administrator account** ticked.

![The page Users, filled in. A green check mark is beside each field.](docs/images/cachyos-8-user.png)

### 7.6 Summary: check this before you press Install

![The Summary. The bars Current and After show the same Windows partitions; in After, the free space has become Boot and CachyOS. The list below names two new partitions.](docs/images/cachyos-9-summary.png)

Compare the bars **Current** and **After**, and read the list below them. All of this must be true:

- [ ] It says **Manual** partitioning.
- [ ] The big NTFS partition is in **After**, with the same size as in **Current**.
- [ ] Every other old partition is still there.
- [ ] Exactly **two** partitions are new: 4 GiB FAT32 at `/boot`, and the big Btrfs.
- [ ] The words "erase" and "delete" and "new partition table" are nowhere.

Take a photo of it. You need it if you ever remove CachyOS.

**Is one line different? Press Back.** Nothing has happened yet.

Then press **Install**. A window asks once more: **Install Now**. From here on, do not turn the laptop off.

**What you should see.** A progress bar, then a page that says it is finished. Restart, and pull the stick out when the screen goes dark.

**If it goes wrong**

- Your disk is not in the list: [The installer does not see the disk](docs/TROUBLESHOOTING.md#the-installer-does-not-see-the-disk).
- It stops with an error: [The installer stops with an error](docs/TROUBLESHOOTING.md#the-installer-stops-with-an-error).

## Step 8: Start CachyOS for the first time

**What to do**

1. The **Limine** menu appears. Choose CachyOS. If you encrypted it, type the passphrase. Sign in.
2. Connect to your Wi-Fi: the network symbol is at the bottom right.
3. Open a terminal: click the menu at the bottom left, type `terminal`, press Enter.
4. Bring CachyOS up to date. Type this, press Enter, type your password (you see nothing while you type) and answer `y`:

   ```bash
   sudo pacman -Syu
   ```

5. Restart. Then check that the graphics card's driver works:

   ```bash
   nvidia-smi
   ```

6. **Restart once more and choose Windows in the menu.** Look at a few of your files. Then start CachyOS again.

**What you should see.** `nvidia-smi` shows a table with the name of your graphics card. Both systems start, and your Windows files are there.

**If it goes wrong**

- No menu, Windows starts: [No menu, the laptop starts Windows](docs/TROUBLESHOOTING.md#no-menu-the-laptop-starts-windows).
- Windows is not in the menu: [Windows is not in the menu](docs/TROUBLESHOOTING.md#windows-is-not-in-the-menu).
- Black screen, or `nvidia-smi` shows no card: [Black screen, or no NVIDIA driver](docs/TROUBLESHOOTING.md#black-screen-or-no-nvidia-driver).
- The clock in Windows is wrong now: [The clock is wrong in Windows](docs/TROUBLESHOOTING.md#the-clock-is-wrong-in-windows).

Leave Secure Boot off.

## Step 9: Install KOMET

Script 2 does this. It explains each change and waits for your `yes`.

**What to do**

1. In CachyOS, open a terminal. Get the script:

   ```bash
   curl -fLO https://raw.githubusercontent.com/noxwavez/Komet/main/setup/linux/2-install-komet.sh
   ```

2. Let it look at the laptop. This changes nothing:

   ```bash
   bash 2-install-komet.sh --check
   ```

3. Nothing is red? Then start it. Do not put `sudo` in front:

   ```bash
   bash 2-install-komet.sh
   ```

4. Answer its questions with `yes`, or press Enter for no. When it needs administrator rights, it says why, shows the command and asks for your password.
5. It asks you to **restart the laptop** once or twice. Do that, open a terminal and type the line from point 3 again. It goes on where it was.
6. Near the end you choose a name and a password for your **KOMET account**, and what KOMET may do. You can change all of that later.

It installs updates, Docker, the link between Docker and your graphics card, then KOMET itself. The model is 15 GB. That is the long part.

**What you should see.** At the end, a list of what works, and the address of KOMET's page: http://localhost:3090/hub/

**If it goes wrong**

- Start the script again first. What has arrived is kept.
- A message about Docker: [Docker says permission denied, or does not answer](docs/TROUBLESHOOTING.md#docker-says-permission-denied-or-does-not-answer).
- The card is not seen: [No graphics card in containers](docs/TROUBLESHOOTING.md#no-graphics-card-in-containers).
- Something else: [Troubleshooting](docs/TROUBLESHOOTING.md). The script's log is `~/.local/state/komet-setup/setup.log`.

<details>
<summary><b>The same by hand, without the script</b></summary>

105 GB must be free (`df -h ~`).

1. Programs:

   ```bash
   sudo pacman -Syu
   sudo pacman -S --needed git python curl docker docker-compose docker-buildx nvidia-container-toolkit python-pyqt6 python-pyqt6-webengine
   sudo pacman -S --needed libreoffice-fresh      # optional: opens the documents KOMET makes
   ```

2. Docker and the card. With the last line, programs you run can use Docker and, through it, do what an administrator can.

   ```bash
   sudo systemctl enable --now docker.service
   sudo nvidia-ctk runtime configure --runtime=docker
   sudo systemctl restart docker.service
   sudo usermod -aG docker "$USER"
   ```

   **Restart the laptop.** This must then show your card:

   ```bash
   docker run --rm --gpus all ubuntu:24.04 nvidia-smi
   ```

3. KOMET. If it breaks off, type the second line again.

   ```bash
   git clone https://github.com/noxwavez/Komet.git ~/Komet-source
   bash ~/Komet-source/scripts/hub/komet-hub.sh install
   ```

4. Your account. The password has 10 characters or more.

   ```bash
   ~/Komet/app/scripts/hub/komet-hub.sh account add <name> --admin
   ```

5. If the terminal does not find `komet`: `fish_add_path ~/.local/bin` (CachyOS' usual shell is fish).

6. Optional: `powerprofilesctl set performance` is faster and louder. In System Settings, **Power Management**, turn sleep off for AC power, so that KOMET keeps answering.

</details>

## Step 10: Sign in and try it

**What to do**

1. Open **KOMET** from the applications menu. Or open http://localhost:3090/hub/ in a browser on the laptop.
2. Sign in with the KOMET account from Step 9. This is not your CachyOS password.
3. A short welcome explains what is where. Choose one of its examples, or type: `Make a small text file with three jokes and show it to me.`
4. Look at **Work** while KOMET works. You see each step there.

![The welcome window: a field for your name, eight themes to choose from, and the buttons Skip and Next.](docs/images/komet-welcome.png)

![A finished answer: KOMET says that the weekly plan is ready, and the button Open Spanish weekly plan.docx stands under it.](docs/images/komet-conversation.png)

**What you should see.** An answer, and a file you can open. The very first answer can take longer, because the model is still being loaded.

**If it goes wrong**

- The page does not open: [KOMET's page does not answer](docs/TROUBLESHOOTING.md#komets-page-does-not-answer).
- You cannot sign in: [I forgot my KOMET login](docs/TROUBLESHOOTING.md#i-forgot-my-komet-login).
- Answers are slow: [Answers are slow](docs/TROUBLESHOOTING.md#answers-are-slow).

**Daily backups are off** unless you said yes to them in the script. You can turn them on at any time: see [Backup](#backup).

## Step 11: KOMET on your phone (optional)

[Tailscale](https://tailscale.com) joins your own devices into a private network. With it your phone reaches KOMET from anywhere. Nothing is opened
to the public internet.

Know this first:

- The laptop's **name** is written into a public list. Only the name. You can change it on Tailscale's page **Machines** before you go on.
- Tailscale's company sees which devices you have, not what you write.
- Everybody you let into your Tailscale network reaches KOMET's sign-in page. So take a good KOMET password.

**What to do.** Script 2 does the laptop's part. If you said no to it, delete the file `~/.local/state/komet-setup/asked` and start the script again. Or by hand:

1. On the laptop:

   ```bash
   sudo pacman -S --needed tailscale
   sudo systemctl enable --now tailscaled.service
   sudo tailscale up --operator=$USER
   ```

2. The last line prints a web address. Open it and sign in, or make an account. The free plan is enough.
3. Open [login.tailscale.com/admin/dns](https://login.tailscale.com/admin/dns). Turn on **MagicDNS**, then **Enable HTTPS** under HTTPS Certificates.
4. On the laptop:

   ```bash
   ~/Komet/app/scripts/hub/komet-hub.sh remote on
   ```

5. On the phone, install the app **Tailscale**, sign in with **the same account** and turn it on.
6. Open the address from point 4 in the phone's browser. Sign in with your KOMET account.

<img src="docs/images/komet-phone.png" width="300" alt="The same conversation on a phone, with the message box at the bottom.">

**What you should see.** KOMET on your phone, also with the phone's Wi-Fi off. The laptop has to be on and awake, in CachyOS.

**If it goes wrong**

- `remote on` names what is missing. Do that, then type it again.
- The phone finds nothing: [Tailscale, or the phone](docs/TROUBLESHOOTING.md#tailscale-or-the-phone).

Never turn on Tailscale's **Funnel** for KOMET. That would put it on the public internet.

# Install on Ubuntu

Do you already use Ubuntu? Then you do not need CachyOS, and you skip Steps 1 to 9. You type the commands yourself, because script 2 is for CachyOS only.

**The state of this:** the packages below were installed in clean copies of Ubuntu 24.04 and 26.04, without a graphics card. The whole way
has **not been done on a real Ubuntu laptop yet.** If you do it, [tell us how it went](https://github.com/noxwavez/Komet/issues).

**You need**

- Ubuntu Desktop **24.04 LTS** or **26.04 LTS**. Kubuntu of the same version should work the same way, but was not tried.
- An NVIDIA graphics card with 12 GB of its own memory. 128 GB of memory is what was tested.
- 105 GB free: `df -h ~` shows it.
- A backup of your files on another disk.

Is something not as it should be after a part? Stop there, and look at [If it goes wrong](#if-it-goes-wrong-on-ubuntu).

## Ubuntu 1: The graphics driver

```bash
sudo apt update && sudo apt upgrade -y
sudo ubuntu-drivers install
```

If it asks for a password for Secure Boot, choose one and remember it: after the restart a blue screen asks for it, under **Enroll MOK**.

**Restart the laptop.** This must then show your card:

```bash
nvidia-smi
```

## Ubuntu 2: Docker

These are the commands of [Docker's own guide](https://docs.docker.com/engine/install/ubuntu/). The first line removes Ubuntu's own Docker, which gets in the way. "Unable to
locate package" or "not installed" is fine there.

```bash
for p in docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc; do sudo apt remove -y $p; done

sudo apt install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "$VERSION_CODENAME")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

## Ubuntu 3: The card inside Docker

These are the commands of [NVIDIA's own guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt update
sudo apt install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
sudo usermod -aG docker "$USER"
```

With the last line, programs you run can use Docker and, through it, do what an administrator can. KOMET needs it.

**Restart the laptop.** This must then show your card again:

```bash
docker run --rm --gpus all ubuntu:24.04 nvidia-smi
```

It does not? Then do not go on: KOMET cannot work without it.

## Ubuntu 4: KOMET

The model is 15 GB, so this takes a while. If it breaks off, type the last line again. What has arrived is kept.

```bash
sudo apt install -y git curl python3 python3-pyqt6 python3-pyqt6.qtwebengine
git clone https://github.com/noxwavez/Komet.git ~/Komet-source
bash ~/Komet-source/scripts/hub/komet-hub.sh install
```

Then make your KOMET account. Put a name of your own in place of `yourname`. It asks for a password of 10 characters or more.

```bash
~/Komet/app/scripts/hub/komet-hub.sh account add yourname --admin
```

Sign out of Ubuntu and in again, so that the terminal finds the `komet` command.

## Ubuntu 5: Try it

Go on with [Step 10](#step-10-sign-in-and-try-it). From there on everything is the same, with two differences:

- Where this guide says `sudo pacman -Syu`, type `sudo apt update && sudo apt upgrade`.
- For [your phone](#step-11-komet-on-your-phone-optional), install Tailscale with `curl -fsSL https://tailscale.com/install.sh | sh` in place of the `pacman` line.

## If it goes wrong on Ubuntu

- `nvidia-smi` finds no card: restart once more. Still nothing? `sudo ubuntu-drivers list` shows the drivers that fit. With Secure Boot on, the driver may be blocked until you go
  through **Enroll MOK**.
- Docker says permission denied: [the same as on CachyOS](docs/TROUBLESHOOTING.md#docker-says-permission-denied-or-does-not-answer).
- The card is not seen in Docker: [No graphics card in containers](docs/TROUBLESHOOTING.md#no-graphics-card-in-containers).
- KOMET's window stays empty or does not open: open http://localhost:3090/hub/ in your browser. It is the same KOMET.
- Anything else: `~/Komet/app/scripts/hub/komet-hub.sh check` says what is wrong and what to type.

# Daily use

KOMET starts with the laptop. Open it from the applications menu, or type `komet` in a terminal.

To type less, let the terminal know the control script for as long as the window is open:

```bash
alias komet-hub.sh=~/Komet/app/scripts/hub/komet-hub.sh
```

## Start and stop

| You want | Type |
|---|---|
| See whether everything is well, and what to do if not | `komet-hub.sh check` |
| Stop KOMET, for a game for example | `komet-hub.sh down` |
| Start it again | `komet-hub.sh up` |
| Open the window | `komet-hub.sh open` |
| See the last messages of all parts | `komet-hub.sh logs` |

## What KOMET may do

Specialists are on at first. Everything else is off until you turn it on. `off` is the way back.

| Type | What it does | Know this |
|---|---|---|
| `komet-hub.sh internet on` | KOMET opens public web pages | A page could mislead it into sending out what is in the conversation. Off, nothing gets out |
| `komet-hub.sh browser on` | It gets a browser of its own, and you can watch | It has none of your sign-ins. It needs the internet switch for web pages |
| `komet-hub.sh tasks on` | It works at times you set | Turn it on in your own Settings too |
| `komet-hub.sh team off` | No specialists | A job can be handed to a helper while this is on |
| `komet-hub.sh switches on` | You can change these in the page, under Settings | For the internet the laptop asks once more on its screen |
| `komet-hub.sh context 64k` | It reads less at a time and is faster | `32k`, `64k`, `128k` or `256k`. It starts with `128k` |

More people on the same laptop: `komet-hub.sh account add <name>`.

## In a terminal

```bash
komet login          # once
komet                # a conversation
komet exec "..."     # one question, one answer
komet doctor         # checks the setup
```

## Update

```bash
~/Komet/app/scripts/hub/komet-hub.sh update
```

If the new version does not start, the old one is put back by itself. `komet-hub.sh back` goes one version back. KOMET never looks for updates by itself.
Update CachyOS now and then with `sudo pacman -Syu`, and restart.

## Backup

```bash
~/Komet/app/scripts/hub/komet-hub.sh backup daily on                      # every day, into ~/Komet/backups
~/Komet/app/scripts/hub/komet-hub.sh backup daily on /run/media/me/disk   # better: onto a second disk
~/Komet/app/scripts/hub/komet-hub.sh backup                               # one now
~/Komet/app/scripts/hub/komet-hub.sh restore                              # lists them; with a name it puts one back
```

The first time, it asks for a passphrase. **Write it on paper. Without it nobody can open a backup, not even you.** The seven newest daily
ones are kept. A stick formatted as exFAT or FAT is refused, because it cannot protect the files. A backup on the laptop's own disk does not help
when the laptop is lost. The models are not in a backup; they are downloaded again.

## Remove

```bash
~/Komet/app/scripts/hub/komet-hub.sh remove-everything --list   # only shows what would go
~/Komet/app/scripts/hub/komet-hub.sh remove-everything          # asks, then deletes KOMET and all its files
```

It offers to keep your saved files and backups. To remove CachyOS too, and give Windows its space back:
[Remove CachyOS](docs/TROUBLESHOOTING.md#remove-cachyos-and-give-windows-its-space-back).

# Help

- **[Troubleshooting](docs/TROUBLESHOOTING.md)**: what you see, and what to do.
- **[Report a problem](https://github.com/noxwavez/Komet/issues)**. In KOMET, Settings, Support has a button that copies the details that help, and nothing private. Never send
  a password, a recovery key, a backup or the file `komet-hub.env`.
- **A security problem**: please not in public. See [SECURITY.md](SECURITY.md).

For the curious: [how KOMET is built](docs/ARCHITECTURE.md), [how fast it is](docs/PERFORMANCE.md), [reporting problems and making your own copy](CONTRIBUTING.md).

![Settings, Support: links to the guide and to Report a problem, and under Health five parts of KOMET, each marked Good.](docs/images/komet-support.png)

# License

KOMET is under the [MIT license](LICENSE). The parts it downloads have licenses of their own: [docs/THIRD-PARTY.md](docs/THIRD-PARTY.md).
