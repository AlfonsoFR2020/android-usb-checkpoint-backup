# Contributing

Use Python 3.13 or later on Windows. The utility has no Python package
dependencies. From the repository directory, run:

    py android_usb_backup.py --help
    py -m unittest discover -s tests -v

Use synthetic inventories, files and TARs for tests. Test backup and
reconstruction against dedicated temporary destinations. Verify interruption
and restart behavior when changing the plan, archive, receipt or cleanup
protocol. Document what was tested and where.

Report reproducible problems using a redacted excerpt and the host, Python,
Android and Platform-Tools versions. Keep phone serials, real file names, raw
logs, backup plans, receipts and archive contents private.
