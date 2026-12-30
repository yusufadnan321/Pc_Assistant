# User guide

## Use

- Start it from the Start menu, or with `LocalPCAssistant.exe` in the portable version.
- The first start shows where data will be stored and asks before writing anything.
- Click a drive to select it. **Show advanced details** gives exact byte counts.
- Press F5 to check the drives again, for example after plugging in a USB drive.

| Used space | Status |
|---|---|
| Below 70% | Healthy |
| 70% up to 85% | Moderate |
| 85% to 95% | Warning |
| Above 95% | Critical |

Sizes use the same units as File Explorer (1 GB = 1024 MB).

## Scan a drive or folder

Open **Storage Scanner**, choose a drive or folder and press **Scan**. You can stop at
any time. Click a column heading to sort.

| Tab | Shows |
|---|---|
| Summary | Space used by each category |
| Worth reviewing | Caches, temporary files, downloads, installers, logs, old backups, development files and similar, from 1 MB |
| Large files | Every file of 10 MB or more |
| Folders | Folders of 1 MB or more by size; open one to see inside |
| Not scanned | What was left out, and why |

- Categories are judged from names and locations only. Files are never opened, so treat
  recommendations as a starting point. **Risk** is the risk of moving or deleting the item.
- "Worth reviewing" can list a folder and also files inside it, so do not add its rows
  together. Summary counts every file once.
- A folder's date is that of the newest file inside it.
- The Windows folder is skipped, except for its temporary, update and log folders,
  unless you tick the box. Protected folders are listed under "Not scanned".
- Links are not followed, and online-only cloud files count as zero because they use no
  space on this PC.

## Find out what changed

Open **Storage Investigation** after scanning. Each finished scan is saved, and the newest
one is compared with an earlier one that you choose. With only one scan, the page lists
large files created in the 7 days before it.

- **Report** keeps measured changes apart from possible explanations. Program names are
  guesses from folder names, because the app does not watch programs at work.
- **Folders** shows changes of 20 MB or more, once each, at the deepest folder that
  accounts for them. Caches and similar folders are shown as one row. **Change** leaves out subfolders that have their own row.
- **Large files** covers files of 10 MB or more. A moved or renamed file shows as one
  file no longer listed and another newly listed.
- **Free space** lists readings taken while the app was in use.
- Growth inside the Windows folder, restore points and protected folders is only shown as
  one total. Scans with and without the whole Windows folder are not compared.

For a useful comparison, scan C: about once a week and whenever space suddenly drops.

## Ask the assistant

Open **Assistant** and type a question. Click a path in an answer to see it in Explorer.

- Why is my C drive getting full?
- Find everything larger than 1 GB on C, then: only videos, or: and on D?
- Show me the largest folders
- Find files that have not been used for six months
- Find unnecessary temporary files
- Is my Downloads folder taking too much space?
- Find duplicate videos
- What changed since the previous scan?
- Move my Projects folder from C to D, or: Organise my Downloads folder. This finds the
  folder, checks the rules and offers to open the File Manager with the form filled in.

Good to know:

- It recognises common English phrases. It is not an AI model and may misunderstand unusual
  wording. Your text only selects one of its built-in answers and is never run as a command.
  The assistant itself never changes files.
- Answers come from the newest scan of the whole drive and say when that was. If there is
  no scan, it offers to make one.
- Lists include files and folders of 10 MB or more.
- "Not used" means not created or changed in that time, because Windows does not reliably
  record when files are opened.
- Its list of duplicates only compares sizes. The Cleanup Manager compares contents.
- The conversation is not saved.

A different interpreter, such as a local AI model, could replace `core/interpreter.py`
without changing the rest.

## Move, copy, rename and sort files

Open **File Manager**, choose what to do, and press **1. Check**. This changes nothing and
shows exactly what would happen. **2. Do it…** asks you to confirm first.

- **Moving to another drive** has two steps. The app copies everything, reads both sides
  back and compares every file. Only then does it ask whether to remove the original. The
  original is deleted, not put in the Recycle Bin. If anything fails, it is left alone.
- **Moving within a drive and renaming** only change the location, so they are immediate.
- **Organise by type** sorts files directly in a folder into Photos, Videos, Music,
  Documents, Archives and Installers. Subfolders and other files stay where they are.
- **Nothing is ever overwritten.** If a name is taken, the new item gets "(2)" and so on.
- **Done before** lists every operation. Moves, renames and sorting can be undone there,
  as long as the files are still in place. Undoing a move between drives has the same two
  steps.

The app refuses to move or rename:

- Windows, Program Files, ProgramData, AppData, caches and other system-managed places
- user profiles and standard folders such as Documents itself (their contents are fine)
- folders of installed programs, and folders that PATH or other settings point to
- anything in use, containing links, or containing online-only cloud files

It warns about shortcuts and development files that depend on the old location, but it
cannot know every program that remembers a path. Dates, attributes and alternate data
streams are kept. Permissions follow the new folder. Comparing reads the files back through
Windows, which may answer partly from memory, so keep separate backups of important files.

## Clean up

Open **Cleanup Manager** and press **1. Check**. Nothing is ticked for you. Click a name to
tick it, read the explanation below the list, then press **2. Clean…** and confirm.

It only ever offers these places:

| What | How it is removed |
|---|---|
| Temporary files and crash reports, untouched for 7 days and not in use | Deleted |
| Caches of Chrome, Edge, Brave, Vivaldi and Firefox | Deleted |
| Offline website data of those browsers, except Firefox (medium risk) | Deleted |
| Caches of VS Code, Cursor, Discord, Slack and Postman | Deleted |
| Package caches of npm and pip | Deleted |
| Recycle Bin of each drive | Emptied; cannot be undone |
| Programs and installers in Downloads older than 30 days | Moved to the Recycle Bin |

- A program must be closed before its cache can be cleaned. Browsers may keep running in the
  background; close them from the icons next to the clock.
- Passwords, history, bookmarks, logins, settings, documents and projects are not touched.
- For Windows update leftovers and previous Windows versions, use Windows Settings > System >
  Storage > Temporary files.

**Duplicates** finds photos, videos, music, documents, archives and installers with exactly
the same contents. System, program and software project folders are left out. Extra copies go
to the Recycle Bin after a final comparison, and one copy always stays.

Every cleanup is listed in File Manager > Done before.

## Monitoring

Monitoring is off until you switch it on in **Monitoring**. While it is on, the app reads how
much space is free on each drive at the interval you choose (5 minutes to 1 hour). It never
scans files for this. It works while the app is open, also when minimised. It does not start
with Windows, and stops when you close the app.

A small notice appears in the corner of the screen when:

- a drive becomes more than 85%, 93% or 95% full;
- the Windows drive has less free space than your limit (5 GB at first);
- a drive has lost more than your limit within a day (2 GB at first), unless this app did it.

Each warning is given once, and again only after the drive had more room in between. The page
also lists space gained, and shows a chart of free space. The line joins the readings; between
them nothing is known. CD and network drives are not watched.

## History and reports

**History** covers a period you choose:

- **Report**: free space now and before, storage recovered and moved, failed actions, the
  largest users of space, growth between scans, and monitoring warnings. **Save report**
  writes it as a text file. It contains folder names, so look through it before sharing it.
- **Actions**: every move, copy and cleanup you confirmed, with its result.
- **Free space**: all readings.

## Where data is stored

Everything is inside the app's own folder:

| Location | Contents |
|---|---|
| `config/settings.json` | Theme, monitoring and other settings |
| `data/assistant.db` | Drive capacity readings, at most one per drive per hour, and up to 30 complete scans of each drive or folder: the newest 5, then one per day (paths, sizes and dates of larger items, never file contents). Also the list of file operations and up to about 1,000 monitoring events. Kept for 1 year unless you change it in Settings |
| `data/reports/` | Reports you saved. Never deleted by the app |
| `logs/` | Error log, limited to about 1 MB |
| `data/tmp/` | Temporary files |

Installed version: uninstall it in Windows Settings > Apps. You are asked whether to delete
settings and history too; reports you saved always stay. Portable version: close the app and
delete its folder.

To update, close the app and install the new version into the same folder. For the portable
version, copy the new files over the old ones. Settings and history stay.

The app may be on the Windows drive, but if that drive is nearly full, another one is better.

## Privacy

The app has no networking code. Network drives are listed but not contacted, so their
capacity is not shown. It does not need administrator rights and leaves nothing
running after you close it.

## Safety

- Nothing is changed before you confirm it. Everything is checked again just before it is done,
  and refused if an item, or a folder above it, changed or became a link in the meantime.
- Windows, installed programs, program settings and this app's own folder cannot be moved.
  Cleaning is limited to the fixed list of places above.
- Text typed to the assistant is only matched against known questions. It is never run.
- Personal files are not deleted directly. An original is removed only after its copy was
  compared and you agreed a second time. Old installers and duplicates go to the Recycle Bin.
  Emptying the Recycle Bin is the exception: what you put there is then gone.
- The app has the same rights as you. It warns you if it is started as administrator.
- Anyone who may change files in this folder could change the program itself. On a PC shared
  with people you do not trust, keep it in a folder that only you may write to.
- No program can rule out every mistake. Keep a backup of files you cannot replace.
