# Architecture and verification model

## Shared-storage scope

The host runs ADB against an authorized physical USB target and reads `/sdcard` through Android's shell user. The phone needs no root access. The workflow does not stage archives on the phone and does not upload data. Readability and the available shell tools depend on Android version, vendor, security policy and device configuration.

## Inventory and job planning

- A device probe checks the required remote utilities and NUL-framed `find` output. The inventory includes path, type and logical size. NUL record framing preserves names containing ordinary whitespace, including line breaks. Records use strict UTF-8. Diagnostic output or malformed records stop planning rather than silently accepting a partial inventory.
- Selection uses shared-storage-relative rules. Exact excludes apply at their component boundaries. Case-sensitive glob rules can match paths and optional cache defaults are opt-in. The planner records the effective exclusions and separates ancestors of excluded branches so an entire recursive directory cannot bypass policy.
- Selected roots are batched into independent jobs. The targets are approximately 256 MiB estimated archive scope, up to 256 roots, and a quoted path-argument budget. The default budget is 12,000, configurable from 4,096 to 20,000 in the JSON profile. The planner accounts for Windows UTF-16 argument units and remote UTF-8 bytes. A single large file may exceed the size target. The plan carries the device identity, estimated sizes and expected members and is saved before any transfer.
- The plan has no snapshot or file locking on the phone. New, removed or resized files inside a selected job can invalidate the TAR. Newly added files outside saved job roots can fall outside the plan. A same-size edit may evade inventory checks. Save a fresh plan in a different destination when you need a new view of the source.

## Transfer, state and recovery

Each job streams uncompressed TAR via `adb exec-out` into a local `.partial`. The phone adds a unique completion marker only after TAR succeeds. The PC confirms the marker, strips it, checks the stream structure, member paths and selection, then hashes the TAR bytes. Job receipts hold expected size and SHA-256. A synchronized temporary receipt is committed before the final archive rename. On re-entry, a verified final or verified partial can be reused. An unverified partial is restarted at the next attempt. An incompatible final is quarantined for review.

The process locks the run state on the host. The summary describes progress and can lag after interruption. Receipts and artifacts determine which jobs can safely be reused. Retry and reconnection waits are bounded. The saved plan remains bound to the same USB device. Filesystem syncs and renames reduce the failure window but are no guarantee against disk failure, loss of a volume, or every power-loss scenario.

New destinations use `.android-backup` for state and `shared-storage` for extracted files. The archive folder inside the state directory holds relocated TARs. Recognized legacy layouts use `_redmi_usb_backup` and `01-Shared-Storage`. Legacy inventory had different size and framing information. The current workflow can validate receipts and apply current extraction controls to recognizable plans. Keep the entire destination and its metadata together.

## Files and archive cleanup

Extract reads the archive bytes and validates supported member types, reconstruction paths, and naming collisions. A Windows filename map preserves safe names where possible and records deterministic alternatives for unsupported components. The program writes each new file to staging and verifies it against the archived bytes before placement. Existing matching files may be reused, while conflicting files are preserved. Modification times are best-effort. Android ownership, permissions and similar metadata do not follow the file to Windows.

The backup state retains a filename mapping and file-integrity manifest. These records distinguish local paths from original Android paths and make offline file verification possible when archive cleanup has been explicitly applied. Cleanup verifies recorded files and the applicable archive inputs before it changes the run. Preview keeps the originals. Apply uses a persistent journal so a restarted run can reconcile a partial cleanup. Keep an independent second copy if you need recovery after deletion or media failure.

| Check | What the check establishes |
| --- | --- |
| Remote marker | The remote TAR command reached its success branch. |
| TAR validation | Structure, termination, file boundaries and planned member policy. |
| Receipt SHA-256 and length | The archive still matches the locally saved receipt. |
| File hash measured from the archive and read back from disk | Extracted bytes are consistent with the archived contents. |
| Durable file manifest | Later independent checking of the extracted local copy, even after eligible archives are removed. |
| Independent source-file SHA-256 | Outside the implementation. A transfer receipt cannot establish this property. |

The utility trusts the PC host and locally held state. Archive and file SHA-256 values do not authenticate the content if an attacker can change both data and receipts. See [the security guidance](security.md).
