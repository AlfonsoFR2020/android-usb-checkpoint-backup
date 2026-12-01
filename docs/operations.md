# Operator guide

These commands use PowerShell on Windows and Python 3.13 or later. Run them from the unpacked repository. Keep the extracted Platform-Tools folder intact. Choose a dedicated destination on a local volume you control. Keep the phone available until you have checked critical files and separate app exports.

## First use and subsequent runs

```powershell
$adb = 'C:\Tools\platform-tools\adb.exe'
$run = 'C:\AndroidBackup\MyPhone'
& $adb version
& $adb devices -l
py .\android_usb_backup.py --help
py .\android_usb_backup.py --version
py .\android_usb_backup.py plan --adb $adb --dest $run
```

The plan is persistent. Inspect `.android-backup/exclusions.txt` and the selected estimate before transferring. For a selective run, add `--profile .\examples\selective.json` to the first `plan` command after reviewing that example against your own needs. The default profile omits nothing. An exclusion is a decision about this run, even if a directory is named `cache`. Once the plan exists, start a separate destination to make a different selection.

`plan` can display an existing plan without reconnecting the phone. The command still requires an ADB executable on `PATH` or a valid `--adb` path.

| Profile field | Meaning |
| --- | --- |
| `exclude` | Exact shared-storage-relative paths, using `/` separators. A matching directory or file and every descendant are omitted. |
| `exclude_globs` | Case-sensitive patterns over relative paths. A single `*`, `?`, or bracket class operates within one path component. A full `**` component matches zero or more components. Review the persisted exclusions after planning. |
| `exclude_app_caches` | Optional automatic treatment of standard external application cache roots. Defaults to `false`. |
| `archive_command_budget` | Integer from 4,096 to 20,000, default 12,000. Caps the quoted path-argument budget per archive job. A larger budget can reduce the number of jobs when long file paths are the binding constraint. |

For folders with many small files, compare two plan previews from separate fresh destinations. More files per job can reduce per-job overhead and increase how much work is replayed after an interruption. Size and maximum-root limits still apply. The selected estimate uses logical file bytes. Actual TAR storage includes headers and block padding.

Planning requires Android's `find` to support the tool's NUL-framed `-printf` format. Inventory scans paths before applying profile rules. An unreadable directory can therefore abort a plan even when a later exclusion would have matched it.

For `adb devices -l`, `device` means the transport is ready, `unauthorized` means the phone must accept the request, and `offline` means ADB cannot currently communicate. If absent, check that the cable supports data, try a direct USB port, and check Windows device recognition or the OEM driver. On Xiaomi builds, Developer options may be under Additional settings. Use standard USB debugging and accept the phone prompt for this PC.

```powershell
py .\android_usb_backup.py backup --adb $adb --dest $run
py .\android_usb_backup.py status --dest $run
```

For more than one USB phone, supply `--device SERIAL` for the intended phone during planning and when needed on subsequent transfers. Use a separate destination per device. The persistent plan pins the connection to the recorded device.

## Disconnects, interruption and disk errors

The transfer uses bounded retries and waits for the expected authorized USB connection after an interruption. If it stops, reconnect the same phone, unlock it, check `adb devices -l`, and run the same destination with `resume`:

```powershell
py .\android_usb_backup.py resume --adb $adb --dest $run
```

You can interrupt intentionally with Ctrl+C. Wait for the process to exit before disconnecting or moving data. Keep the TARs and their entire state directory together. A `.partial` file without a matching verification receipt is unfinished. Resume starts that job again. Do not copy it over a trusted final archive.

| Symptom | Action |
| --- | --- |
| Device absent, offline or unauthorized | Use a known USB data cable and direct port, unlock the phone, and confirm the RSA prompt. On Windows, check the device driver. Stop transfers before restarting the ADB server. |
| Wrong device or ambiguous selection | Reconnect the original phone or pass the exact intended USB device serial. Do not edit the saved serial to force another device onto that plan. |
| Missing completion marker, corrupt TAR or stall | Retry after stabilizing USB. Inspect the event or per-job error log privately. If the same job fails with stable USB, look for unreadable paths, unsupported device utilities, or a changing source. |
| Planned paths changed | Pause apps writing to shared storage, especially large downloads or offline content. Keep old archive receipts. Use a clean destination for a fresh plan when appropriate. |
| Insufficient space | Free space outside the run, or close the tool and move a verified copy of the complete run to a roomier local volume. Allow room for archives, staged files, extracted copies, and any quarantined archive. |
| Archive quarantined | Preserve the quarantined copy for inspection. Recreate that job from the original source if possible. Verify archives again after the retry. |
| File conflict during extraction | Existing bytes differ from the archive. Keep both versions separately. Resolve the conflict outside the live run before attempting extraction again. |

## Extract, verify and plan a restoration

```powershell
py .\android_usb_backup.py verify --dest $run
py .\android_usb_backup.py extract --dest $run
py .\android_usb_backup.py verify --dest $run
py .\android_usb_backup.py restore-plan --dest $run
```

Extraction verifies the selected TARs and reconstructs their directory hierarchy on the PC. It uses temporary staging and verifies written file bytes before committing them. Matching existing files can be reused. Unsafe paths and archive member types are rejected, and an existing divergent file is preserved. Ordinary names stay intact where safe; incompatible names and case-insensitive collisions get deterministic replacements. The filename mapping links the Android originals to their Windows paths. Keep the mapping and per-file manifest alongside the extracted files.

The restore plan verifies the extracted files and prints JSON with original Android paths, mapped local paths, file sizes, and digests. The utility has no phone write command. To recover selected files, use a supported import or standard file transfer for the destination device and app. Keep an independent copy of the run and its metadata. File contents and hierarchy do not restore app-private state, credentials, protected databases, or Android permissions.

Use `--extract-after` with `backup`, `resume`, or `supplement` if you want extraction to follow successful transfer in a single invocation. Cleanup still requires a separate command.

The extraction report can estimate potential archive compression by sampling TAR contents. Extraction itself leaves the TAR format uncompressed. The estimate varies with file mix and should not be used as a guarantee for provisioning disk space.

## Back up previously excluded paths

Use the primary plan as input and a different, empty destination. Supplementary selection uses a fresh inventory and only takes paths that were eligible under the primary plan's saved exclusions. A supplementary profile can continue omitting paths you still do not want.

```powershell
$supp = 'C:\AndroidBackup\MyPhone-Supplement'
$primary = Join-Path $run '.android-backup\plan.json'
py .\android_usb_backup.py supplement --adb $adb --dest $supp `
  --supplement-from $primary
py .\android_usb_backup.py verify --dest $supp
py .\android_usb_backup.py extract --dest $supp
py .\android_usb_backup.py verify --dest $supp
```

Supplementary selection is for previously excluded content, independent of the primary checkpoint set. Use `resume` against the supplementary destination if that transfer is interrupted. Use the primary plan's actual path if it lives in the legacy `_redmi_usb_backup` layout.

Start with `examples/supplementary.json` only if you intend to retain its fictional skip rules. Edit a private local copy to reflect the files you have decided to keep excluded.

## Preview and apply cleanup

If you intend to retain the original TARs, stop after verification. Cleanup checks the extracted files against durable records and verifies the planned archived copies are eligible before proceeding. Preview is the default. Check the printed summary and maintain an independent copy of irreplaceable files before applying deletion.

```powershell
py .\android_usb_backup.py cleanup --dest $supp
py .\android_usb_backup.py cleanup --dest $supp --apply
py .\android_usb_backup.py verify --dest $supp
```

Apply acts within the selected destination. It leaves extracted files and verification metadata available for later verification. Once redundant TARs have been removed, archive-based extraction is no longer available for those jobs from that run. Preserve a second copy if you need file recovery after disk failure or later corruption. If cleanup is interrupted, keep the journal, manifests and remaining files together and rerun the same cleanup command.

When finished, disable USB debugging or revoke the PC's authorization if you no longer need it. Keep archives and manifests in restricted or encrypted local storage. Do not post raw logs or state online.
