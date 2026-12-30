> [!WARNING]
> ## Beta version: use at your own risk
>
> This app is still being tested. **It can move and permanently delete files.** Before you use it:
>
> - **Back up** everything you cannot replace.
> - **Read every message** before you confirm. Cleaned caches and an emptied Recycle Bin cannot
>   be restored.
> - **Start small**, with one item you do not need. If you are not sure what something is, leave
>   it alone.
>
> The app comes **without any warranty**. The author is not responsible for lost files or other
> damage. See the [licence](LICENSE).

<img src="docs/images/icon.png" width="72" alt="">

# Local PC Assistant

**Find out what fills your drives, and make room safely.** For Windows 10 and 11. Free, works
offline, and changes nothing until you confirm it.

![Dashboard with two drives](docs/images/dashboard.png)

## About this project

Windows shows that a drive is full, but not clearly why. This app shows what uses the space and
what has grown, explains in plain words how risky it is to remove something, and helps you move
or clean it step by step. It is written in Python by Yusuf Adnan and is open source, so anyone
can check what it does.

## Download

Go to the [**Releases page**](../../releases) and choose one file:

| File | For whom |
|---|---|
| `LocalPCAssistant-…-Setup.exe` | **Most people.** Installs the app with a Start menu entry. No administrator rights needed |
| `LocalPCAssistant-…-Portable.zip` | Without installing: unpack all of it, then start `LocalPCAssistant.exe` |

You need 64-bit Windows 10 or 11, and nothing else.

### Windows shows a warning?

Windows may say **"Windows protected your PC"** or name an unknown publisher. New programs
without a paid certificate get this message. If you downloaded the file from the Releases page
above, choose **More info > Run anyway**. If you are not sure, do not run it.

To check that a download is genuine, open PowerShell in its folder, run
`Get-FileHash LocalPCAssistant-1.0-Setup.exe` with the name of your file, and compare the result
with `SHA256SUMS.txt` on the Releases page.

## What it does

| Page | Use it to |
|---|---|
| Dashboard | See how full each drive is |
| Storage Scanner | Find large files and folders, with advice on each |
| Storage Investigation | See what grew between two scans |
| Assistant | Ask questions such as "Why is my C drive full?" It knows fixed phrases and is not an AI model |
| File Manager | Move, copy, rename and sort files. Copies are checked, moves can be undone |
| Cleanup Manager | Clear caches, temporary files and duplicates |
| Monitoring | Get a warning when space runs low, while the app is open |
| History | Read and save reports |

![Storage Scanner with items worth reviewing](docs/images/scanner.png)
![Cleanup Manager with its explanation of each item](docs/images/cleanup.png)

## First steps

1. **Scan** your C: drive in Storage Scanner. This only looks.
2. Open **Cleanup Manager** and press **1. Check**. Nothing is ticked for you.
3. Tick one item, read the explanation, press **2. Clean…** and confirm.

The [user guide](docs/GUIDE.md) explains every page.

## Privacy and safety

- **No internet use.** The app has no network code, accounts, advertising or usage tracking.
- **Your data stays in the app's own folder.** It holds names and sizes of files, never their
  contents.
- **Windows, program and settings folders are protected** from being moved.
- Caches and temporary files are deleted for good. Old installers and duplicates go to the
  Recycle Bin.

## Help and source code

Found a problem? [Report it here](../../issues). Remove personal file and
folder names first, because reports are public.

To run or change the source code, see [Development](docs/DEVELOPMENT.md). The licence is
[MIT](LICENSE): free to use and change, without warranty.
