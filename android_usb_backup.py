"""Rootless USB backup, with independently verified TAR checkpoints."""

import argparse
import hashlib
import json
import os
import pathlib
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

from backup_files import FileOperations, guarded_path
from backup_planning import covered, load_profile, make_archive_plan, parse_inventory, safe_relative

VERSION = "0.1.0"
STALL_SECONDS = 120
RECONNECT_SECONDS = 180
MAX_RETRIES = 3
BLOCK = 4 * 1024 * 1024
STATE_NAME = ".android-backup"
LEGACY_STATE = "_redmi_usb_backup"
FIND_INVENTORY = r"find -H /sdcard {depth}-printf '%M\0%s\0%p\0'"
ARCHIVE_NAME = re.compile(r"(?:android-backup|redmi)-[0-9]{8}-[0-9]{6}-[0-9]{4,}\.tar")
P = pathlib.Path


class OfflineError(RuntimeError):
    pass


def read_json(path):
    guarded_path(path.parent, path)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path, data):
    guarded_path(path.parent, path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, suffix=".tmp", mode="w", encoding="utf-8", delete=False
        ) as stream:
            temp = P(stream.name)
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def file_digest(path):
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        while chunk := stream.read(BLOCK):
            length += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), length


def checked_writable(root, path):
    guarded_path(root, path)
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise RuntimeError(f"Expected a private, regular working file: {path.name}")
    return path


def discover_usb(adb, expected=None):
    """Return one verified USB transport and its optional ADB transport ID."""
    try:
        listing = subprocess.run([adb, "devices", "-l"], capture_output=True, timeout=5)
        if listing.returncode:
            raise RuntimeError("ADB could not list devices. Run adb devices -l for details.")
        rows = [line.split() for line in listing.stdout.decode("utf-8").splitlines()]
        authorized = [row for row in rows if len(row) >= 2 and row[1] == "device"]
        usb = {row[0] for row in authorized if any(field.startswith("usb:") for field in row[2:])}
        # Some official ADB backends omit usb: from the long listing.
        if authorized and (expected not in usb if expected is not None else not usb):
            probe = subprocess.run([adb, "-d", "get-serialno"], capture_output=True, timeout=5)
            if probe.returncode == 0:
                usb.add(probe.stdout.decode("utf-8").strip())
            elif not usb and len(authorized) > 1 and b"more than one" in probe.stderr.lower():
                raise RuntimeError("ADB cannot distinguish multiple USB devices. Connect only the intended USB device.")
    except subprocess.TimeoutExpired:
        return None

    candidates = [row for row in authorized if row[0] in usb and (expected is None or row[0] == expected)]
    if len(candidates) > 1:
        raise RuntimeError("Multiple authorised USB devices. Use --device with exactly one serial.")
    if not candidates:
        return None
    serial, _, *details = candidates[0]
    ids = [part[13:] for part in details
           if part.startswith("transport_id:") and part[13:].isascii() and part[13:].isdigit()]
    if not ids and sum(row[0] == serial for row in authorized) != 1:
        raise RuntimeError("ADB reports ambiguous transports for the selected serial.")
    return serial, ids[0] if ids else None


class Backup(FileOperations):
    def __init__(self, destination, adb, device=None, *, create=True):
        self.root = P(os.path.abspath(destination))
        guarded_path(P(self.root.anchor), self.root)
        legacy = self.root / LEGACY_STATE
        current = self.root / STATE_NAME
        for path in (legacy, current):
            guarded_path(self.root, path)
        if legacy.exists() and current.exists():
            raise RuntimeError("Both legacy and current state exist. Use an unambiguous backup destination.")
        self.state = legacy if legacy.exists() else current
        self.archives = self.state / "archives"
        self.output = self.root / ("01-Shared-Storage" if self.state == legacy else "shared-storage")
        self.staging = self.state / "extraction-staging"
        self.plan_path = self.state / "plan.json"
        self.summary_path = self.state / "summary.json"
        self.report_path = self.state / "extraction-report.json"
        self.mapping_path = self.state / "filename-mapping.json"
        self.manifest_path = self.state / "extracted-file-manifest.json"
        self.cleanup_path = self.state / "cleanup-status.json"
        self.adb = str(adb)
        self.device = device
        self.transport_id = None
        if create:
            self.state.mkdir(parents=True, exist_ok=True)
        elif not self.state.is_dir():
            raise RuntimeError("No backup state found at this destination.")
        self.acquire_lock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.lock.close()

    def acquire_lock(self):
        import msvcrt

        path = self.state / "backup.lock"
        checked_writable(self.root, path)
        self.lock = path.open("a+b")
        try:
            self.lock.seek(0, 2)
            if self.lock.tell() == 0:
                self.lock.write(b"0")
                self.lock.flush()
            self.lock.seek(0)
            msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            self.lock.close()
            raise RuntimeError("Another process may be using the backup or the state is unwritable.") from error

    def log(self, message):
        line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + str(message)
        print(line, flush=True)
        path = self.state / "events.log"
        checked_writable(self.root, path)
        with path.open("a", encoding="utf-8", errors="backslashreplace") as stream:
            stream.write(line + "\n")

    def wait_usb(self, expected=None):
        if expected and self.device and self.device != expected:
            raise RuntimeError("Requested USB device differs from the saved plan.")
        identity = expected or self.device
        deadline = time.monotonic() + RECONNECT_SECONDS
        announced = False
        while time.monotonic() < deadline:
            device = discover_usb(self.adb, identity)
            if device:
                serial, self.transport_id = device
                return serial
            if not announced:
                self.log("Waiting for the intended authorised USB connection. Check adb devices -l.")
                announced = True
            time.sleep(3)
        raise OfflineError("USB reconnection timed out. Reconnect and resume.")

    def target(self, serial):
        return ["-t", self.transport_id] if self.transport_id else ["-s", serial]

    def remote_bytes(self, serial, command, timeout):
        marker = "__ANDROID_READ_OK_" + uuid.uuid4().hex + "__"
        remote = command + " && printf '%s' " + shlex.quote(marker)
        result = subprocess.run([self.adb, *self.target(serial), "exec-out", remote],
                                capture_output=True, timeout=timeout)
        if result.returncode or result.stderr or not result.stdout.endswith(marker.encode("ascii")):
            details = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError("Phone command did not finish cleanly." + (" " + details if details else ""))
        return result.stdout[:-len(marker)]

    def inventory(self, serial):
        try:
            probe = "command -v tar >/dev/null && " + FIND_INVENTORY.format(depth="-maxdepth 0 ")
            parse_inventory(self.remote_bytes(serial, probe, timeout=15))
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            raise RuntimeError("The phone must provide TAR and NUL-capable find -printf under /sdcard.") from error
        self.log("Reading shared-storage names and logical file sizes. No phone files are staged.")
        return parse_inventory(self.remote_bytes(serial, FIND_INVENTORY.format(depth=""), timeout=600))

    def make_plan(self, serial, profile, supplement_from=None):
        supplement = None
        if supplement_from is not None:
            original = P(os.path.abspath(supplement_from))
            guarded_path(P(original.anchor), original)
            if original == self.plan_path:
                raise RuntimeError("Use a different destination for the supplementary backup.")
            supplement = read_json(original)
        plan = make_archive_plan(serial, load_profile(profile), self.inventory(serial), supplement)
        exclusions = self.state / "exclusions.txt"
        checked_writable(self.root, exclusions)
        # Quote paths to keep embedded newlines unambiguous during review.
        exclusions.write_text("".join(json.dumps(path, ensure_ascii=False) + "\n"
                                      for path in plan["excluded"]), encoding="utf-8")
        save_json(self.plan_path, plan)
        return plan

    def archive_name(self, job):
        name = job.get("name")
        if not isinstance(name, str) or not ARCHIVE_NAME.fullmatch(name):
            raise RuntimeError("Unexpected archive filename in the saved plan.")
        return name

    def read_plan(self):
        plan = read_json(self.plan_path)
        if not isinstance(plan, dict) or plan.get("version") not in (2, 3):
            raise RuntimeError("Incompatible backup plan.")
        if not isinstance(plan.get("serial"), str) or not plan["serial"]:
            raise RuntimeError("Missing USB device in backup plan.")
        if any(type(plan.get(key)) is not int or plan[key] < 0 for key in ("original_kib", "selected_kib")):
            raise RuntimeError("Invalid backup size in plan.")
        if not isinstance(plan.get("excluded"), list):
            raise RuntimeError("Invalid exclusion list in plan.")
        excluded = {safe_relative(path) for path in plan["excluded"]}
        if not isinstance(plan.get("jobs"), list) or not plan["jobs"]:
            raise RuntimeError("No jobs in backup plan.")
        names = set()
        for job in plan["jobs"]:
            if not isinstance(job, dict):
                raise RuntimeError("Invalid archive job in backup plan.")
            name = self.archive_name(job)
            if name in names or type(job.get("kib")) is not int or job["kib"] < 0:
                raise RuntimeError("Invalid or repeated archive job in backup plan.")
            names.add(name)
            for key in ("paths", "expected"):
                if not isinstance(job.get(key), list) or not job[key]:
                    raise RuntimeError(f"Missing {key} in plan.")
                for path in job[key]:
                    safe_relative(path)
            roots = set(job["paths"])
            expected = set(job["expected"])
            if not roots.issubset(expected) or any(
                not covered(path, roots) or covered(path, excluded) for path in expected
            ):
                raise RuntimeError("The saved plan contains inconsistent path or exclusion records.")
            if plan["version"] == 3:
                files = job.get("expected_files")
                if not isinstance(files, dict) or not files.keys() <= expected or any(
                    type(size) is not int or size < 0 for size in files.values()
                ):
                    raise RuntimeError("The saved plan contains invalid file sizes.")
        return plan

    def validate_archive(self, path, job, excluded):
        guarded_path(self.root, path)
        length = path.stat().st_size
        if length < 1024 or length % 512:
            raise RuntimeError("Invalid TAR archive length.")

        roots = set(job["paths"])
        expected = set(job["expected"])
        sizes = job.get("expected_files")
        seen = set()
        regular = set()
        with path.open("rb") as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
            for member in archive:
                name = safe_relative(member.name.rstrip("/"))
                if name in seen:
                    raise RuntimeError(f"Duplicate archive member: {name!r}")
                if not covered(name, roots) or covered(name, excluded):
                    raise RuntimeError(f"Unexpected or excluded archive member: {name!r}")
                if member.type not in (tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.AREGTYPE) or member.sparse:
                    raise RuntimeError(f"Unsupported member type: {name!r}")
                if sizes is not None and (name not in expected or member.isdir() == (name in sizes)):
                    raise RuntimeError(f"Unexpected archive member or changed entry type: {name!r}")
                if member.isreg():
                    if member.size < 0 or member.offset_data + member.size > length - 1024:
                        raise RuntimeError(f"Truncated file: {name!r}")
                    if sizes is not None and sizes[name] != member.size:
                        raise RuntimeError(f"Source file size changed since planning: {name!r}")
                    regular.add(name)
                seen.add(name)
            # TarFile stops at the first zero header. Check the whole remainder.
            if length - archive.offset < 1024:
                raise RuntimeError("Missing TAR termination blocks.")
            stream.seek(archive.offset)
            while padding := stream.read(BLOCK):
                if padding.count(0) != len(padding):
                    raise RuntimeError("Unexpected data after the TAR end marker.")

        if any(covered(posixpath.dirname(name), regular) for name in seen):
            raise RuntimeError("A TAR file is also used as a parent directory.")
        missing = expected - seen
        if missing:
            raise RuntimeError(f"{len(missing)} planned archive entries are missing. Review source changes.")
        checksum, size = file_digest(path)
        return {"bytes": size, "sha256": checksum, "members": len(seen),
                "verified_at": time.strftime("%Y-%m-%d %H:%M:%S")}

    def locate_archive(self, name):
        self.archive_name({"name": name})
        original = self.root / name
        relocated = self.archives / name
        for path in (original, relocated):
            guarded_path(self.root, path)
            if path.exists() and not path.is_file():
                raise RuntimeError(f"Expected a regular TAR file: {name}")
        if original.exists() and relocated.exists():
            raise RuntimeError(f"Duplicate archive locations: {name}")
        return relocated if relocated.is_file() else original

    def receipt_matches(self, archive, name):
        self.archive_name({"name": name})
        receipt = self.state / (name + ".json")
        for path in (archive, receipt):
            guarded_path(self.root, path)
        if not receipt.is_file() or not archive.is_file():
            return False
        try:
            record = read_json(receipt)
            if archive.stat().st_size != record["bytes"]:
                return False
            checksum, size = file_digest(archive)
            return size == record["bytes"] and checksum == record["sha256"]
        except (KeyError, TypeError, ValueError):
            return False

    def recover_completed(self, job):
        name = self.archive_name(job)
        final = self.locate_archive(name)
        partial = self.root / (name + ".partial")
        receipt = self.state / (name + ".json")
        if self.receipt_matches(final, name):
            return True
        if not final.exists() and self.receipt_matches(partial, name):
            os.replace(partial, self.root / name)
            return True
        if final.exists():
            quarantine = final.with_name(final.name + ".unverified-" + str(time.time_ns()))
            guarded_path(self.root, quarantine)
            final.rename(quarantine)
            self.log("Quarantined unverified archive: " + quarantine.name)
        receipt.unlink(missing_ok=True)
        return False


    def transfer(self, serial, job, excluded):

        name = self.archive_name(job)

        final = self.root / name
        partial = self.root / (name + ".partial")

        receipt = self.state / (name + ".json")
        error_log = self.state / (name + ".log")
        for path in (final, receipt):
            guarded_path(self.root, path)
        for path in (partial, error_log):
            checked_writable(self.root, path)

        command = " ".join(
            shlex.quote(x)
            for x in [
                "tar", "-cf", "-",
                "-C", "/sdcard", "--"
            ] + job["paths"]
        )

        # A marker is emitted only after remote TAR
        # succeeds. Randomise per transfer attempt
        # to reduce accidental marker collisions.

        for attempt in range(1, MAX_RETRIES + 1):

            self.wait_usb(serial)

            available = shutil.disk_usage(
                self.root
            ).free

            if partial.exists():
                available += partial.stat().st_size

            required = (
                int(job["kib"] * 1024 * 1.3)
                + 128 * 1024**2
            )

            if available < required:
                raise RuntimeError(
                    "Insufficient destination storage."
                )

            footer = (
                "__ANDROID_TAR_OK_"
                + uuid.uuid4().hex
                + "__"
            ).encode("ascii")

            remote_command = (
                command
                + " && printf '%s' "
                + shlex.quote(
                    footer.decode("ascii")
                )
            )
            arguments = [self.adb, *self.target(serial), "exec-out", remote_command]
            if len(subprocess.list2cmdline(arguments).encode("utf-16-le")) // 2 >= 32767:
                raise RuntimeError("ADB command exceeds the Windows limit. Use a smaller archive command budget.")

            self.log(
                f"{name}: attempt "
                f"{attempt}/{MAX_RETRIES}"
            )

            process = None

            try:

                with (
                    partial.open("wb") as output,
                    error_log.open("wb") as errors
                ):

                    # CRITICAL: binary archives must use
                    # exec-out, not ordinary adb shell.

                    process = subprocess.Popen(
                        arguments,
                        stdout=output,
                        stderr=errors
                    )

                    started = time.monotonic()
                    last_change = started
                    last_sample = started
                    last_size = 0

                    while process.poll() is None:

                        time.sleep(2)

                        size = partial.stat().st_size
                        now = time.monotonic()

                        speed = (
                            (size - last_size)
                            / max(now - last_sample, 0.1)
                        )

                        print(
                            f"\r  {size / 1048576:.1f} MiB"
                            f" | {speed / 1048576:.2f} MiB/s"
                            f" | {now - started:.0f}s",
                            end="",
                            flush=True
                        )

                        if size > last_size:
                            last_change = now

                        if (
                            now - last_change
                            > STALL_SECONDS
                        ):
                            raise TimeoutError(
                                "Transfer stalled."
                            )

                        last_size = size
                        last_sample = now

                    print()

                    if process.returncode != 0:
                        raise RuntimeError(
                            "ADB transport failed."
                        )

                    output.flush()
                    os.fsync(output.fileno())

                if error_log.stat().st_size:
                    raise RuntimeError(
                        "Remote diagnostics detected; "
                        "see " + error_log.name
                    )

                self.log(
                    "Checking remote completion marker..."
                )

                with partial.open("r+b") as f:

                    length = f.seek(0, 2)

                    if length < len(footer):
                        raise RuntimeError(
                            "Incomplete transfer."
                        )

                    f.seek(-len(footer), 2)

                    if f.read() != footer:
                        raise RuntimeError(
                            "Remote TAR completion "
                            "not confirmed."
                        )

                    f.truncate(length - len(footer))
                    f.flush()
                    os.fsync(f.fileno())

                self.log(
                    "Validating archive and SHA-256..."
                )

                record = self.validate_archive(
                    partial, job, excluded
                )

                # Persist receipt before rename.
                # Recovery recognises a verified partial
                # archive following an interruption.

                save_json(receipt, record)

                os.replace(partial, final)

                self.log(
                    f"VERIFIED: {name}"
                    f" | {record['members']} entries"
                    f" | {record['bytes']/1048576:.1f} MiB"
                )

                return True

            except Exception as error:

                self.log("FAILED: " + str(error))

            finally:

                if (
                    process is not None
                    and process.poll() is None
                ):
                    process.kill()
                    process.wait()

            if attempt < MAX_RETRIES:
                time.sleep(3)

        return False


    def backup(self, profile=None, plan_only=False, supplement_from=None, *, resume=False, supplement=False):
        guarded_path(self.root, self.cleanup_path)
        if self.cleanup_path.exists() and not plan_only:
            raise RuntimeError("Archive cleanup has started here. Verify this copy offline or use a new destination.")
        if self.plan_path.exists():
            plan = self.read_plan()
            if profile is not None and (plan["version"] != 3 or load_profile(profile) != plan["profile"]):
                raise RuntimeError("The saved policy differs. Omit --profile to reuse the plan or choose a new destination.")
            if supplement_from is not None:
                raise RuntimeError("This destination already has a plan. Omit --supplement-from to reuse it.")
            if supplement and not plan.get("supplement_origin"):
                raise RuntimeError("The saved plan is a primary backup. Use a separate supplementary destination.")
            if not plan_only:
                self.wait_usb(plan["serial"])
            self.log("Existing backup plan recovered.")
        else:
            if resume:
                raise RuntimeError("No saved plan to resume. Run plan or backup first.")
            if supplement and supplement_from is None:
                raise RuntimeError("The first supplementary run needs --supplement-from.")
            serial = self.wait_usb()
            plan = self.make_plan(serial, profile or {}, supplement_from)

        jobs = plan["jobs"]
        excluded = set(plan["excluded"])
        print(f"Inventoried: {plan['original_kib'] / 1048576:.2f} GiB")
        print(f"Selected: {plan['selected_kib'] / 1048576:.2f} GiB in {len(jobs)} independent jobs")
        print(f"Excluded paths: {len(excluded)}. Review {self.state / 'exclusions.txt'}")
        print(f"Destination free: {shutil.disk_usage(self.root).free / 1073741824:.2f} GiB")
        if plan_only:
            print("Plan only. No archives transferred.")
            return True

        verified = {}
        failed = []

        def summarize():
            pending = [job["name"] for job in jobs if job["name"] not in verified]
            summary = {"verified": list(verified), "failed": failed, "pending": pending,
                       "verified_bytes": sum(verified.values()), "complete": not pending}
            save_json(self.summary_path, summary)
            return summary

        try:
            for index, job in enumerate(jobs, 1):
                name = job["name"]
                print(f"\nJob {index}/{len(jobs)} · {name} · estimated {job['kib'] / 1024:.1f} MiB")
                if self.recover_completed(job):
                    self.log("SKIP: previously verified archive.")
                else:
                    try:
                        ok = self.transfer(plan["serial"], job, excluded)
                    except OfflineError as error:
                        self.log(error)
                        ok = False
                    if not ok:
                        failed.append(name)
                        break
                verified[name] = self.locate_archive(name).stat().st_size
                summarize()
        finally:
            summary = summarize()

        print(f"Verified jobs: {len(verified)}/{len(jobs)}")
        print(f"Verified TAR bytes: {summary['verified_bytes']:,}")
        print(f"Pending jobs: {len(summary['pending'])}")
        if summary["complete"]:
            print("ALL PLANNED BACKUP JOBS VERIFIED SUCCESSFULLY.")
        else:
            print("BACKUP INCOMPLETE. Reconnect or resolve the failure and resume.")
        return summary["complete"]

    def status(self):
        plan = self.read_plan()
        print(f"{len(plan['jobs'])} planned archive jobs. Recorded state follows. Run verify to check bytes.")
        for path in (self.summary_path, self.report_path, self.cleanup_path):
            guarded_path(self.root, path)
            if path.exists():
                print("\n" + path.name)
                print(json.dumps(read_json(path), indent=2, ensure_ascii=False))


def benchmark(adb, device=None):
    import base64

    transport = discover_usb(adb, device)
    if transport is None:
        raise RuntimeError("Connect and authorize one intended USB device first.")
    serial, transport_id = transport
    target = ["-t", transport_id] if transport_id else ["-s", serial]
    command = r"dd if=/dev/zero bs=1048576 count=2 2>/dev/null && printf '\012\015\032\377'"
    expected = bytes(2 * 1024 * 1024) + b"\x0a\x0d\x1a\xff"
    candidates = [
        ("Raw exec-out", ["exec-out", command], False),
        ("Raw shell", ["shell", "-T", "-n", command], False),
        ("Base64 shell", ["shell", "-T", "-n", f"({command}) | base64 -w 0"], True),
    ]
    results = []
    for label, args, encoded in candidates:
        started = time.monotonic()
        try:
            result = subprocess.run([adb, *target, *args], capture_output=True, timeout=30)
            elapsed = time.monotonic() - started
            data = base64.b64decode(result.stdout, validate=True) if encoded else result.stdout
            valid = result.returncode == 0 and not result.stderr and data == expected
            print(f"{label}: {len(data) / 1048576 / max(elapsed, 0.000001):.2f} MiB/s · "
                  f"binary integrity {'PASS' if valid else 'FAIL'}")
        except (ValueError, subprocess.TimeoutExpired) as error:
            print(f"{label}: {type(error).__name__} · binary integrity FAIL")
            valid = False
        results.append(valid)
    # Ordinary shell is diagnostic only. The production transport must pass.
    return results[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Android USB Checkpoint Backup on Windows")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("command", choices=["plan", "backup", "resume", "extract", "supplement",
                                           "verify", "cleanup", "status", "benchmark", "restore-plan"])
    parser.add_argument("--dest", type=P, help="Local dedicated backup destination")
    parser.add_argument("--adb", default="adb", help="ADB executable path or command on PATH")
    parser.add_argument("--device", help="Exact authorised USB serial as shown by adb devices -l")
    parser.add_argument("--profile", type=P, help="JSON exclusion profile for planning")
    parser.add_argument("--supplement-from", type=P, help="Primary plan.json for a new supplementary destination")
    parser.add_argument("--extract-after", action="store_true", help="Extract verified archives after a successful transfer")
    parser.add_argument("--apply", action="store_true", help="Permanently remove eligible, verified TARs after full revalidation")
    args = parser.parse_args(argv)
    if sys.platform != "win32" or sys.version_info < (3, 13):
        parser.error("Windows with Python 3.13 or later is required.")

    if args.apply and args.command != "cleanup":
        parser.error("--apply is only for cleanup.")
    if args.extract_after and args.command not in ("backup", "resume", "supplement"):
        parser.error("--extract-after requires backup, resume or supplement.")
    if args.supplement_from and args.command not in ("plan", "supplement"):
        parser.error("--supplement-from requires plan or supplement.")
    online = args.command in ("plan", "backup", "resume", "supplement", "benchmark")
    if args.command != "benchmark" and args.dest is None:
        parser.error("--dest is required for this command.")
    if args.profile is not None and (not online or args.command == "benchmark"):
        parser.error("--profile is only for planning or backing up.")
    if args.device is not None and not online:
        parser.error("--device is only for commands that connect to Android.")
    adb = args.adb
    if online:
        adb = shutil.which(adb)
        if not adb:
            parser.error("ADB was not found. Install official Platform-Tools or supply --adb.")
    if args.command == "benchmark":
        return 0 if benchmark(adb, args.device) else 1

    profile = None if args.profile is None else load_profile(read_json(P(os.path.abspath(args.profile))))
    with Backup(args.dest, adb, args.device, create=args.command in ("plan", "backup", "supplement")) as operation:
        if online:
            completed = operation.backup(profile, plan_only=args.command == "plan",
                                         supplement_from=args.supplement_from, resume=args.command == "resume",
                                         supplement=args.command == "supplement")
            if not completed:
                return 1
            if args.extract_after:
                operation.extract()
        elif args.command == "cleanup":
            operation.cleanup(apply=args.apply)
        else:
            {
                "extract": operation.extract,
                "verify": operation.verify,
                "status": operation.status,
                "restore-plan": operation.restore_plan,
            }[args.command]()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace", line_buffering=True)
    try:
        result = main()
    except KeyboardInterrupt:
        print("Interrupted. Checkpoints remain available.", file=sys.stderr)
        result = 130
    except (OSError, RuntimeError, tarfile.TarError, ValueError, subprocess.SubprocessError) as error:
        print(f"STOPPED: {error}", file=sys.stderr)
        result = 1
    sys.exit(result)
