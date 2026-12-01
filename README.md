# Android USB Checkpoint Backup

Selective Android shared-storage backup for Windows. Stream files over an authorized USB connection and pick up where you left off if the cable disconnects. The tool uses Android Debug Bridge (ADB) without root and creates its TAR archives on the PC.

![License MIT](https://img.shields.io/badge/license-MIT-00675b) ![Python 3.13 or newer](https://img.shields.io/badge/Python-3.13%2B-326789) ![Host Windows](https://img.shields.io/badge/host-Windows-445a65)

[See what gets copied](#what-gets-backed-up) · [Follow the beginner guide](#beginner-guide)

## What gets backed up?

The tool copies ordinary files from the phone’s **main shared-storage folder**, which Android calls `/sdcard`. Despite the name, that usually means the internal storage you browse in the phone’s Files app. A file must be readable over authorized USB debugging, included in the saved plan, and successfully transferred. [How Android organizes files](https://developer.android.com/training/data-storage)

| What you want to keep | What this tool can do | What to use for anything missing |
| --- | --- | --- |
| Camera photos, videos, and screenshots | Copies readable files in folders such as `DCIM`, `Pictures`, and `Movies`. Camera files are in scope by default. | Download or export anything that exists only in cloud storage. |
| Documents, downloads, music, and recordings | Copies readable local files in folders such as `Documents`, `Download`, and `Music`. App exports saved here, such as a contacts `.vcf` file, can be copied too. | Export the data from its app first if it only appears inside that app. |
| Pictures and attachments saved by chat apps | Copies readable files the app saved in shared storage, including accessible folders under `Android/media`. A copied attachment carries no conversation history. | Use the chat app’s own backup or transfer option for conversations. |
| Contacts, texts, call history, and phone settings | Android stores these as managed app or system data. The tool does not read those stores directly. | Use Android’s device backup, contact sync, or a supported export. Confirm each category on the new phone. |
| Installed apps, app settings, game saves, logins, and authenticator accounts | Android isolates app-private storage and credentials. USB debugging on an unrooted phone does not grant the access needed to copy them. A readable cache or offline download may still be tied to the original app, account, or device. | Reinstall apps and use their supported backup, sync, account-transfer, or recovery methods. Transfer authenticator accounts before losing access to the old phone. |
| A separate physical SD card, a work profile, or another user’s files | The tool inventories the single `/sdcard` root exposed to its USB session. It does not scan other storage volumes or profiles separately. | Check and copy those locations using their own file browser, administrator-approved export, or card reader. |
| The whole phone, ready to restore | The result is a set of local archives and optionally extracted files. It contains no Android system image and cannot put files back on the phone automatically. | Use Android’s setup transfer or the maker’s migration tools for device setup. Copy or import the recovered files as needed. |

[Android backup and restore guide](https://support.google.com/android/answer/2819582) · [Switch to a new Android device](https://support.google.com/android/answer/6193424)

**What “verified” means.** The tool checks the archives against the saved selection and checks local copies against their recorded hashes. A successful run confirms that its planned jobs finished. It does not inventory protected or cloud-only data, compare hashes calculated on the phone, or take a snapshot of files as they change. Android can also deny access to some shared folders, such as parts of `Android/data`. A permission error during inventory can stop planning even if you intended to exclude that folder.

**Before resetting the old phone.** Review any exclusions, extract the backup, and open files from each category you care about. On the new phone, separately check contacts, messages, chat history, app state, and account access. Keep the old phone and the backup until those checks are done.

## Beginner guide

Check [what gets backed up](#what-gets-backed-up) before starting. You’ll preview the backup first, then copy and open your files on the PC.

### 1. Download the project and tools

Install [Python 3.13 or newer](https://www.python.org/downloads/windows/). Download [Google’s Platform-Tools for Windows](https://developer.android.com/tools/releases/platform-tools) and unzip them. Keep `adb.exe` with the other files from that ZIP. On this GitHub page, click **Code → Download ZIP** and unzip the project too. Open the project folder in File Explorer, type `powershell` in the address bar, and press Enter. That opens PowerShell in the folder containing `android_usb_backup.py`.

### 2. Connect and check your phone

On the phone, enable **Developer options** and **USB debugging**. On some Xiaomi phones, tap the MIUI or OS version repeatedly, then look under **Additional settings**. Unlock the phone, connect it with a USB data cable, and accept **Allow USB debugging** for your PC. [Android USB debugging guide](https://developer.android.com/studio/debug/dev-options)

In PowerShell, change the first path to where you unzipped `adb.exe`. The second is where your backup will go. Choose a new, dedicated folder with space for both the archives and the copied files. Keep this PowerShell window open for the remaining steps.

```powershell
$adb = 'C:\Tools\platform-tools\adb.exe'
$run = 'C:\AndroidBackup\MyPhone'
py --version
& $adb devices -l
```

Continue when you see your phone listed with the word `device`. For `unauthorized`, unlock the phone and accept the prompt. For `offline` or an empty list, reconnect and try a different data cable or USB port. If `py` is unavailable, try `python --version` and use `python` below. For your first run, leave just one USB phone connected.

### 3. Preview, then copy

```powershell
py .\android_usb_backup.py plan --adb $adb --dest $run
```

Check the selected size and available space. The preview saves a plan on the PC and transfers no archives. The default applies no exclusions. If you add an exclusion profile later, use a new backup folder and review `.android-backup/exclusions.txt` there.

```powershell
py .\android_usb_backup.py backup --adb $adb --dest $run
```

Wait for **ALL PLANNED BACKUP JOBS VERIFIED SUCCESSFULLY.** If the cable comes out or you stop the run, reconnect the **same phone** and use the same backup folder. Verified archives are reused. The unfinished archive starts again from its beginning.

```powershell
py .\android_usb_backup.py resume --adb $adb --dest $run
```

### 4. Open and check your files

Run these commands one at a time after the backup succeeds. Extraction turns the archives into regular folders. Verification rechecks the local copies.

```powershell
py .\android_usb_backup.py extract --dest $run
py .\android_usb_backup.py verify --dest $run
explorer.exe "$run\shared-storage"
```

Open a few important files and check that all the categories you need are present before resetting your old phone. Keep the archives with the backup. Cleanup is optional and is covered in the [operator guide](docs/operations.md), along with multiple phones, exclusion profiles, and supplementary backups.

## What makes a checkpoint recoverable

```mermaid
flowchart LR
    A[Authorized Android shared storage] --> B[Inventory and saved selection plan]
    B --> C[Independent TAR jobs over adb exec-out]
    C --> D[Completion marker, TAR checks, local SHA-256]
    D --> E[Receipts and recoverable PC archives]
    E --> F[Optional verified extraction and filename map]
    F --> G[Optional, explicitly approved archive cleanup]
```

- **Select with a recorded policy.** Start with all accessible files, or opt into exact paths, glob patterns, or cache rules through a JSON profile. A configurable command budget can group more small files per job without changing what is selected. An independent supplementary destination can recover previously omitted files without replaying the original selection.
- **Resume at the archive boundary.** Each uncompressed TAR has a separate receipt. A remote marker confirms the phone-side TAR command finished. The PC validates the archive structure and membership, hashes the TAR bytes, and saves the receipt before the final rename.
- **Recover usable files on Windows.** Extract into `shared-storage`, verify file bytes against the archives, and consult the saved mapping for Android names that Windows cannot store as-is. The mapping and file manifest stay with the run.
- **Control archive retention.** `cleanup` previews the effect and `cleanup --apply` explicitly authorizes deleting eligible redundant TAR files after extraction verification. If you want to retain the original TARs, leave cleanup unapplied.

## Commands

| Command | Use |
| --- | --- |
| `plan` | Create or inspect a plan without transferring archives. |
| `backup` / `resume` | Transfer selected jobs, verifying existing checkpoints before reuse. |
| `status` | Read saved state and reports. |
| `verify` | Recheck archive receipts and, where available, extracted-file hashes. |
| `extract` | Reconstruct the local file hierarchy and verify bytes. |
| `supplement` | Recover eligible paths omitted by a primary plan to a separate destination. |
| `cleanup` | Preview verified archive cleanup. Add `--apply` to authorize it. |
| `restore-plan` | Inspect a local restoration plan. It does not write to the phone. |
| `benchmark` | With the phone connected, run the small binary USB transport probe. |

Run `py .\android_usb_backup.py --help` for options, or `--version` for the version. [Technical manual (PDF)](docs/Android_USB_Backup_Manual.pdf) · [Operator guide](docs/operations.md) · [Technical notes](docs/architecture.md) · [Case study](docs/benchmarks.md)

## Observed hardware result

In the original Redmi Note 12 Pro migration on Windows, the selection plan went from 20.59 GiB inventoried to 4.53 GiB selected, about 78% less planned data. The prototype retained 15 verified archives after a real USB interruption and later finished the remaining 27. The final set held 42 verified TARs totaling 4.50 GiB. The local extraction report records 14,614 verified extracted files totaling 4.48 GiB.

The operator confirmed the supplementary prototype also ran on the actual device. Its saved records agree on 363 verified and removed TARs and 1.775 GiB reclaimed. The reconstructed directory contained 36,577 files totaling 1.717 GiB, matching the saved extraction report. The two prototype runs together report 405 verified archives, 51,191 reconstructed files and about 6.20 GiB of reconstructed data. [Evidence details](docs/benchmarks.md#supplementary-prototype-evidence)

A controlled 2 MiB probe measured 9.36 MiB/s for byte-exact `adb exec-out` and 0.11 MiB/s for byte-exact Base64 over shell (about 85× on those rounded readings). Raw shell moved bytes faster in that probe but failed the integrity check. These measurements describe the original setup, not guaranteed rates on other hardware. [Methods and evidence](docs/benchmarks.md)

The consolidated checkout uses automated synthetic tests. See [what was verified](docs/validation.md) for the distinction between those tests and the prototype hardware reports. The local archive and extraction digests do not compare bytes against independently hashed source files.

## Contributing and license

Run `py -m unittest discover -s tests -v` on Windows. Share only synthetic fixtures or a small redacted reproducer. Keep private paths, filenames, device serials, inventories, logs, receipts, and TAR files out of issues and commits.

[MIT License](LICENSE)
