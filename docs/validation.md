# Feature validation

| Feature | Original prototype and local evidence | Consolidated checkout |
| --- | --- | --- |
| Authorized binary USB transfer | Redmi Note 12 Pro with Windows, Python 3.15 and Platform-Tools. `exec-out` passed the 2 MiB byte-exact probe. | Simulated transport and binary payloads. The current checkout has not been run against the physical phone. |
| Selective planning and recoverable checkpoints | The saved selection omitted about 78% of the accessible inventory estimate. A real disconnection left 15 verified archives. The resumed prototype skipped them and finished the remaining 27. | Synthetic planning, marker handling, archive verification, device binding and resumed transfers. |
| File extraction and Windows mapping | The primary run reconstructed 14,614 files. A separate read-only comparison rehashed all 14,614 files against their archived bytes. The local report records 94 Windows path mappings. | Synthetic archives and local destinations exercise mapping, conflicts, verification and extraction. |
| Supplementary selection and cleanup | The operator confirmed successful prototype supplementary recovery and cleanup on the phone migration. Local report counts agree on 363 verified/removed TARs, 36,577 files, 1.717 GiB reconstructed and 1.775 GiB reclaimed. The remaining files were counted and measured, and the deleted TARs were unavailable for re-audit. | Synthetic selection and cleanup tests. No consolidated hardware execution or independent rehash of the historical supplementary output is claimed. |
| Verification after cleanup | Historical report and metadata were retained. This does not establish independent historical per-file manifest verification after deletion. | Synthetic tests exercise durable manifest verification after cleanup. |
| Source-side hashes or writing a restore | No source-side cryptographic comparison or complete Android restore was demonstrated. | Outside the tool's design. `restore-plan` prints local reconstruction information and does not write to Android. |

The prototype runs together report 405 verified archives, 51,191 reconstructed files and about 6.20 GiB of reconstructed data. The archive count includes 363 cleaned-up supplementary TARs. See [benchmark and local-audit details](benchmarks.md).

The consolidated validator also rechecked all 42 relocated primary TARs offline against their saved receipts. All 4,831,008,256 archived bytes matched that record. This check did not connect to Android.

On Windows with Python 3.15.2, the release test suite ran 38 cases: 37 passed and one was skipped because the host does not allow creating symlinks. The separate Windows reparse-point test passed. To reproduce them, run `py -m unittest discover -s tests -v` on Windows with Python 3.13 or later. The suite uses synthetic data.
