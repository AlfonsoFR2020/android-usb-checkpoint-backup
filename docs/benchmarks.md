# Benchmark and recovery case study

## Setup and scope

The original prototype ran against an unrooted Xiaomi Redmi Note 12 Pro, connected to a Windows host using Google Android SDK Platform-Tools, PowerShell and Python 3.15. The measurements describe that device and setup. The consolidated checkout's tests use synthetic files and mocked transport. They do not establish another hardware configuration or an end-to-end restoration result.

## Controlled synthetic USB probe

The incident investigation sent 2 MiB of zeros ending with four control or high bytes. A valid probe required exact byte equality after transport and, for Base64, after decoding. Elapsed time included launching the individual ADB command. Each mode was measured on the same setup.

| Transport | Reported rate | Byte comparison |
| --- | ---: | --- |
| Raw `adb exec-out` | 9.36 MiB/s | Passed |
| Raw `adb shell -T -n` | 15.63 MiB/s | Failed |
| Base64 over `adb shell` | 0.11 MiB/s | Passed |

The two passing modes differed by about 85× using the rounded published values. The faster raw shell value did not represent a valid transfer. Base64 was a useful integrity workaround and too slow for the workload, which is why the production transport uses raw `exec-out`. The comparison applies only to this probe.

## Production and recovery

| Observation | Evidence |
| --- | --- |
| 20.59 GiB accessible inventory, 4.53 GiB selected, 16.07 GiB reduction, about 78.02% of the inventory estimate | Persisted primary plan. Figures independently rounded. |
| Original raw shell rejected invalid TAR length. Base64 produced a verified first archive. | Prototype event log and operator run record. |
| 15 verified archives, 1.17 GiB retained, 27 pending at first interruption | USB interruption at job 16. About 113.5 MiB of its stream had arrived, but the remote marker was absent. The roughly three-minute reconnect window expired. |
| 27 remaining jobs completed. Resumed session lasted 3:58. | Later event log. All 15 finalized archives were skipped. Job 16 was retransferred from the beginning. |
| 42 verified TARs totaling 4,831,008,256 bytes, or 4.50 GiB | Final run summary. The earlier handbook's read-only audit rechecked archive structure, saved membership and local digests against all 42 receipts. |
| Peak instantaneous sample of 21.47 MiB/s, about 13 MiB/s active aggregate, roughly six active minutes | Operator-reported. Active time excludes initial experiments, planning and USB unavailability. Peak is a console sample, not a sustained rate. |
| 14,614 files extracted and verified, 4,813,679,189 bytes (4.48 GiB), 94 mapped paths, 42 archives relocated | Local extraction report and separate archive-to-reconstruction hash audit across all 14,614 files. The initial prototype preflight stopped on an Android filename ending with a literal period. The revised mapper enabled extraction. |

The extraction report estimated approximately 10.11% compressibility from samples. It was an estimate for this archive mix, and no archived bytes were compressed in that measurement. The estimate does not include assumptions about the source or a compression-level comparison.

The evidence covers success against the selected backup plan, verification of local TAR bytes against receipts, and prototype extraction verification against archived bytes. No independently computed source-side file hashes or full restoration check were collected.

## Supplementary prototype evidence

The operator later confirmed that supplementary recovery, verified extraction and cleanup ran on the actual phone, preserving the original data and saved metadata. A later read-only check located the local prototype's plan, summary, extraction report and cleanup journal. The 363 verified job names matched the 363 removed job names. Verified and reclaimed TAR bytes both totaled 1,906,260,480, or 1.775 GiB. No TAR remained in the checked archive location.

The reconstructed directory contained 36,577 files and 1,843,442,351 bytes, or 1.717 GiB, matching the extraction report. The audit counted the files and summed lengths. It did not rehash those files, re-run cleanup, or verify bytes from the deleted TARs. The two prototype runs therefore report 405 verified archives, 51,191 reconstructed files and about 6.20 GiB of reconstructed data. That archive count includes supplementary TARs that were subsequently removed. The consolidated suite exercises supplementary planning, reconstruction and cleanup separately with synthetic data.

## Synthetic small-file planning check

A synthetic directory with 1,200 long-name 1 KiB files and an excluded sibling produced 13 planned jobs at the standard command budget of 12,000 and eight jobs at 20,000. Both plans had the same selected membership. This checks batching and replay boundaries. It does not measure transfer speed or predict job counts on other folders.
