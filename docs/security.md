# Security and privacy

- Enable USB debugging only when needed. Authorize your trusted PC, and revoke debugging authorization or turn off USB debugging when you finish. Download ADB from [Android Developers](https://developer.android.com/tools/releases/platform-tools).
- Choose a dedicated directory on a local volume you control. The utility writes archives, extracted files and run state to that location. Shared-storage backups are plaintext unless the volume or another storage tool encrypts them.
- A plan can contain a serial and filesystem inventory. Receipts, extraction reports, manifests and logs can contain filenames, directory names and metadata. Treat them as sensitive. Public examples and tests should use fictional names and synthetic data.
- Keep the working directory private and separate from any location writable by untrusted processes. Path and archive checks reduce accidental traversal, collisions and unsafe links. They do not authenticate a backup or make a concurrently attacker-controlled filesystem safe.
- Recheck receipts and extracted bytes before using a backup to retire a phone. Keep multiple copies of irreplaceable data. `cleanup --apply` can permanently remove redundant local TARs. An extraction manifest helps detect changes afterward but cannot recreate missing bytes.
- Report bugs with the committed revision, Windows/Python/ADB versions, a short redacted error, and synthetic reproduction steps. Remove any device serial, private data, full path or raw archive from an issue or pull request.
- Shared-storage restoration requires human review. The utility does not write to Android. Use an app's documented export and import for protected databases, account credentials and other application state.
