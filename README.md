<img src="logo.png" width="96" align="right" alt="Rainbarrel logo">

# Rainbarrel

A lightweight, point-and-click way to keep your own copy of iPhone / iCloud photos on an external drive, so an iCloud
outage, a locked account or an accidental delete can't take them with it. Back up whenever you like; Rainbarrel
only adds what's new and can remind you when it's been a while.

![Rainbarrel screens](screenshots/00%20Overview.png)

More screens (sample data): [First run - choose your drive](screenshots/01%20First%20run%20-%20choose%20your%20drive.png) · [Home](screenshots/02%20Home.png) · [Back up photos](screenshots/03%20Back%20up%20photos.png) · [Backup in progress](screenshots/04%20Backup%20in%20progress.png) · [Backup finished](screenshots/05%20Backup%20finished.png) · [Find duplicates](screenshots/06%20Find%20duplicates.png) · [Removed items](screenshots/07%20Removed%20items.png) · [Health check](screenshots/08%20Health%20check.png) · [Second copy](screenshots/09%20Second%20copy.png) · [History](screenshots/10%20History.png) · [Settings](screenshots/11%20Settings.png) · [Dark mode](screenshots/12%20Dark%20mode.png)

## What it does
- **Copies** photos and videos (including iCloud `.zip` downloads) onto the drive, sorted into date folders by when they were taken (`Year/Year-Month` unless you pick another layout in Settings). Each month has **Pictures**, **Videos** and **Live Photo clips** folders, so Videos holds only real videos (Settings → *Separate photos and videos*). Drag the Processing folder onto the window, or use Browse.
- **Checks every copy.** It reads each file back from the drive and compares it to the original before counting it as done.
- **Never stores the same file twice.** Anything already on the drive is skipped, so importing the same folder again does no harm.
- **Finds look-alike duplicates**, such as the same photo on both phones, a copy sent by text, or resized copies. You review them side by side before anything is removed.
- **Removed items can be undone.** Duplicates go to a *Removed items* area first. Files you later delete for good are still remembered, so they won't come back in a future backup.
- **Health check:** re-reads the whole drive to catch missing or damaged files.
- **Second copy:** keeps a matching copy on a second drive, copying only what changed.
- **Settings and History:** folder layout, default folder, names, file types, reminders, theme; a log of every backup and change.
- **Read-only toward iCloud and your phones.** It never deletes anything there.

## One-time setup (Windows)
**Option A — install Rainbarrel (recommended)**
1. Install Python from https://www.python.org/downloads/ (tick **"Add python.exe to PATH"**). Only needed for this step.
2. Double-click **`Install or Update Rainbarrel (Windows).bat`** and wait a few minutes.
3. Done: a **Rainbarrel** shortcut appears on your Desktop and in the Start menu
   (right-click it in Start → *Pin to taskbar* if you like). You can delete the download folder and Python.
   - First launch: if Windows shows *"Windows protected your PC"*, click **More info → Run anyway** (the exe isn't code-signed).
   - If **Smart App Control** blocks it, there's no "allow this one app" option. Either turn Smart App Control off
     (Windows Security → App & browser control → Smart App Control settings; on many PCs it can't be turned back on
     without resetting Windows), or use Option B below.
   - Rainbarrel opens in its own window, like any program. Close the window to quit (if a backup is running, it asks first and stops safely).
   - The program lives in `%LOCALAPPDATA%\Rainbarrel\app` (log file: `%LOCALAPPDATA%\Rainbarrel\rainbarrel.log`). To remove it, run `Uninstall Rainbarrel (Windows).bat`
     (your photos are not touched).

**Option B — run without building**
Double-click **`Start Rainbarrel (Windows).bat`** (Mac: `Start Rainbarrel (Mac).command`). Needs Python installed; a console window stays open behind the app.

Then, on **Home**, choose your external drive.

## Updating Rainbarrel
1. Unzip the new version.
2. Close Rainbarrel, then double-click **`Install or Update Rainbarrel (Windows).bat`**.

What's replaced: only the program in `%LOCALAPPDATA%\Rainbarrel\app`.
What's kept: your photos and their index (on the drive), your settings (`%USERPROFILE%\.rainbarrel.json`),
history, and the log. The new version is put in place only after it's fully copied, and the previous version is kept:
**`Roll back Rainbarrel (Windows).bat`** switches back to it (run it again to switch forward).

**Updating from 1.2 or older:** your drive keeps its current folders. To get Pictures / Videos / Live Photo clips,
go to Settings → tick *Separate photos and videos* → **Apply**. Files are moved, not copied; update your second copy
afterwards.

If an update changes the drive's index, Rainbarrel first saves a copy of it next to it
(`vault.db.before-upgrade-v…`). A computer with an older Rainbarrel then refuses to open that drive, with a message to
update, instead of risking it. Settings added in a new version start at their defaults; your existing settings are kept.

If this project is on GitHub, every push also builds Rainbarrel automatically (Actions tab → latest run → *Rainbarrel-windows* zip; unzip and run `Rainbarrel.exe`).

## Each backup
1. **Get the photos onto the computer.** The *Back up photos* page has step-by-step help for each way:
   - **iCloud for Windows** (best for repeat backups): turn on *Photos* with *Download originals*; photos land in
     the *iCloud Photos* folder and stay up to date. Point Rainbarrel at that folder every time. Only new photos
     are read in full, so repeat backups of a large folder are quick.
   - **First full backup** of a big library: ask Apple for a copy of your data at privacy.apple.com
     (*Request a copy of your data* → iCloud Photos). Apple emails download links, usually within a week; Rainbarrel
     takes the `.zip` files as they are.
   - **iCloud.com**: up to 1,000 at a time → Download → **Unmodified Originals**. Good for a handful of recent photos.
   - **Cable**: on the phone, set *Settings → Photos → Transfer to Mac or PC → **Keep Originals*** first.
   Downloads from iCloud.com, Apple's data copy or a cable go into a **Processing** folder on the external drive,
   e.g. `E:\Processing` (keep it outside the `Rainbarrel` folder).
2. Open Rainbarrel → **Back up photos** → pick the folder → say whose photos → **Start backup**.
   - Photos already in the backup are skipped; only new ones are added.
   - *Delete after copying* empties a Processing folder as it goes. It's refused for iCloud folders, because
     deleting there can delete the photos from iCloud too.
3. Repeat for the other phone/account.
4. (Optional) **Find duplicates** → review look-alikes → **Remove selected**.
5. Once or twice a year: **Health check**. Home reminds you (timing is in Settings).
6. (Optional) **Second copy** → **Update second copy**, if you keep a second drive.

How often is up to you: Settings → *Remind me to back up every* 1, 2, 3, 6 or 12 months, or never. Home shows
the newest photo already backed up for each person, so you know where to start downloading next time.

## What isn't kept
Rainbarrel keeps the **photo and video files** (with their dates and the information inside them). It doesn't keep
things that live only in the Photos app or iCloud: albums, favourites, hidden status, captions, people/face names,
and Memories. Edited photos are kept as the **original** (what *Unmodified Originals* / *Keep Originals* give you).
Shared Albums aren't part of your iCloud Photos download; save anything you want from them first.

Browse the backup any time in File Explorer: `E:\Rainbarrel\Library`.

## Tagging photos (later, optional)
If you later use a tagging app such as digiKam on `E:\Rainbarrel\Library`, set it to save tags in **XMP sidecar
files only** (it must not change the photo files). Rainbarrel moves those `.xmp` files with their photo and the
health check ignores them. Don't delete, move or rename photos in the other app.

## What's on the drive
```
Rainbarrel/
  Library/2026/2026-03/Pictures/IMG_1234.HEIC          ← your photos (normal files; open them
  Library/2026/2026-03/Videos/IMG_1300.MOV                with anything; layout set in Settings)
  Library/2026/2026-03/Live Photo clips/IMG_1234.MOV    ← the moving part of a Live Photo
  Quarantine/…                         ← removed duplicates, until you delete them for good
  vault.db                             ← index (don't delete)
```
If two different photos have the same name (common with two iPhones), the second one is saved as `IMG_1234~2.HEIC`. Neither is overwritten.

## For developers
```
pip install -r requirements.txt pytest
# build/install the exe (on Windows): run "Install or Update Rainbarrel (Windows).bat"
python -m pytest tests
python -m rainbarrel            # app window
python -m rainbarrel --browser  # in the web browser (--port 8765 --no-browser)
```
