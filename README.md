# Android USB Checkpoint Backup

Selective Android shared-storage backup for Windows. Stream files over an authorized USB connection and pick up where you left off if the cable disconnects. The tool uses Android Debug Bridge (ADB) without root and creates its TAR archives on the PC.

![License MIT](https://img.shields.io/badge/license-MIT-00675b) ![Python 3.13 or newer](https://img.shields.io/badge/Python-3.13%2B-326789) ![Host Windows](https://img.shields.io/badge/host-Windows-445a65)

The tool backs up files that the Android shell can read under `/sdcard`. It does not create a system image or recover app-private databases, credentials, authenticator accounts, DRM media, or complete chat histories. Use the Android or app-specific export tools for those; keep the source phone until you have checked all the data you need.

## Quick start

1. Install [Python 3.13 or newer for Windows](https://www.python.org/downloads/windows/) and extract [Google Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) to a local folder. The tool uses the Python standard library. Download and unpack this repository, then open PowerShell in its directory.
2. Enable Developer options and USB debugging. Menu names vary by Android build. On some Xiaomi builds, Developer options appears under Additional settings after repeatedly tapping the MIUI or OS version entry. Unlock the phone, connect with a USB data cable, and accept the RSA debugging prompt for your trusted PC. [Android USB debugging guide](https://developer.android.com/studio/debug/dev-options)
3. Check ADB and create a plan in a dedicated local destination with space for both the TARs and the extracted files.

```powershell
$adb = 'C:\Tools\platform-tools\adb.exe'
$run = 'C:\AndroidBackup\MyPhone'
py --version
& $adb devices -l
py .\android_usb_backup.py plan --adb $adb --dest $run
```

The intended phone should show `device`. For multiple USB phones, add `--device SERIAL` with the exact serial from `adb devices -l`. Keep serials out of public reports. If ADB is on `PATH`, you can omit `--adb`. Use `python` instead of `py` if that is how your Python installation is configured.

4. Review the selected size, job count, and `.android-backup/exclusions.txt`. The default applies no content exclusions. To change the selection policy of an existing plan, use a fresh destination.

```powershell
py .\android_usb_backup.py backup --adb $adb --dest $run
py .\android_usb_backup.py status --dest $run
py .\android_usb_backup.py verify --dest $run
py .\android_usb_backup.py extract --dest $run
py .\android_usb_backup.py verify --dest $run
```

If the cable disconnects, reconnect and authorize the **same phone**, then run `resume` with the same `--dest`. The tool checks existing archives against their receipts and retries unfinished archives from the beginning of each job. See [the operator guide](docs/operations.md) for recovery, supplementary backups, file reconstruction, and cleanup.

Add `--extract-after` to `backup`, `resume`, or `supplement` to run verified extraction after the transfer completes. Archive cleanup is a separate choice.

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
