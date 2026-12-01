import contextlib
import hashlib
import io
import json
import pathlib
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import android_usb_backup as backup
import backup_planning as planning


DEVICE = "SYNTHETIC-USB"
BINARY = bytes(range(256)) + b"\x0a\x0d\x1a\xff"
ODD_NAME = "example data \u03a9 and 'quotes'\nline.txt"
FAKE_ADB = pathlib.Path(__file__).with_name("fake_adb_process.py")
REAL_POPEN = subprocess.Popen
REAL_SLEEP = time.sleep


def write_tar(path, files, directories=()):
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as archive:
        for directory in directories:
            member = tarfile.TarInfo(directory)
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
        for name, payload in files:
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))


class FixtureTransport:
    """Run a real child process while substituting only the ADB command."""

    def __init__(self, responses):
        self.responses = iter(responses)
        self.commands = []

    def launch(self, argv, **kwargs):
        self.commands.append(argv)
        mode, fixture = next(self.responses)
        return REAL_POPEN([sys.executable, str(FAKE_ADB), mode, str(fixture), argv[-1]], **kwargs)


class PlanningTests(unittest.TestCase):
    def test_nul_inventory_preserves_non_ascii_spaces_quotes_and_line_breaks(self):
        odd = "Documents/" + ODD_NAME
        fields = ["drwxrwx---", "4096", "/sdcard/",
                  "drwxrwx---", "4096", "/sdcard/Documents",
                  "-rw-rw----", str(len(BINARY)), "/sdcard/" + odd]
        data = ("\0".join(fields) + "\0").encode()
        inventory = planning.parse_inventory(data)
        self.assertIn("", inventory)
        self.assertEqual(inventory[odd], ("-", len(BINARY)))
        with self.assertRaises(RuntimeError):
            planning.parse_inventory(data[:-1])

    def test_globs_match_components_and_preserve_camera_files_by_default(self):
        inventory = {
            "": ("d", 0), "DCIM": ("d", 0), "DCIM/photo.jpg": ("-", 5),
            "Documents": ("d", 0), "Documents/discard.tmp": ("-", 5),
            "Documents/saved.TMP": ("-", 5), "Documents/Nested": ("d", 0),
            "Documents/Nested/saved.tmp": ("-", 5),
        }
        profile = planning.load_profile({"exclude_globs": ["Documents/*.tmp"]})
        plan = planning.make_archive_plan(DEVICE, profile, inventory)
        files = {path for job in plan["jobs"] for path in job["expected_files"]}
        self.assertEqual(files, {"DCIM/photo.jpg", "Documents/saved.TMP", "Documents/Nested/saved.tmp"})
        self.assertEqual(plan["excluded"], ["Documents/discard.tmp"])

    def test_unsupported_source_member_requires_explicit_exclusion(self):
        inventory = {"": ("d", 0), "links": ("l", 32), "keep.txt": ("-", 5)}
        with self.assertRaisesRegex(RuntimeError, r"(?i)(unsupported|exclude)"):
            planning.make_archive_plan(DEVICE, planning.load_profile({}), inventory)
        plan = planning.make_archive_plan(DEVICE, planning.load_profile({"exclude": ["links"]}), inventory)
        self.assertEqual(plan["jobs"][0]["expected"], ["keep.txt"])


class TransportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = pathlib.Path(temp.name)
        self.root = self.scratch / "backup"
        self.operation = self.open_backup(self.root)
        muted = contextlib.redirect_stdout(io.StringIO())
        muted.__enter__()
        self.addCleanup(muted.__exit__, None, None, None)

    def open_backup(self, destination):
        operation = backup.Backup(destination, "synthetic-adb")
        self.addCleanup(operation.lock.close)
        return operation

    def job_fixture(self, number=1, folder="Documents", filename=ODD_NAME):
        name = f"android-backup-20000101-000000-{number:04d}.tar"
        entry = folder + "/" + filename
        job = {"name": name, "paths": [folder], "kib": 8, "expected": [folder, entry],
               "expected_files": {entry: len(BINARY)}}
        fixture = self.scratch / f"synthetic-{number}.tar"
        write_tar(fixture, [(entry, BINARY)], [folder])
        return job, fixture

    @contextlib.contextmanager
    def fake_transport(self, responses):
        transport = FixtureTransport(responses)
        with (
            patch.object(backup.subprocess, "Popen", side_effect=transport.launch),
            patch.object(backup.time, "sleep", side_effect=lambda _: REAL_SLEEP(0.01)),
        ):
            yield transport

    def test_binary_exec_out_preserves_archive_and_removes_marker(self):
        job, fixture = self.job_fixture()
        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            self.fake_transport([("valid", fixture)]) as transport,
        ):
            self.assertTrue(self.operation.transfer(DEVICE, job, set()))

        args = transport.commands[0]
        self.assertIn("exec-out", args)
        self.assertNotIn("shell", args)
        self.assertIn(" && ", args[-1])
        final = self.root / job["name"]
        self.assertEqual(final.read_bytes(), fixture.read_bytes())
        with tarfile.open(final, "r:") as archive:
            self.assertEqual(archive.extractfile("Documents/" + ODD_NAME).read(), BINARY)
        receipt = json.loads((self.operation.state / (job["name"] + ".json")).read_text("utf-8"))
        self.assertEqual(receipt["sha256"], hashlib.sha256(fixture.read_bytes()).hexdigest())
        self.assertEqual(receipt["bytes"], fixture.stat().st_size)

    def test_remote_tar_argument_carries_quotes_and_newline_as_one_path(self):
        job, fixture = self.job_fixture()
        entry = job["expected"][-1]
        job["paths"] = job["expected"] = [entry]
        write_tar(fixture, [(entry, BINARY)])

        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            self.fake_transport([("valid", fixture)]) as transport,
        ):
            self.assertTrue(self.operation.transfer(DEVICE, job, set()))

        arguments = shlex.split(transport.commands[0][-1])
        self.assertEqual(arguments[arguments.index("--") + 1], entry)

    def test_missing_marker_and_malformed_stream_retry_before_valid_checkpoint(self):
        job, fixture = self.job_fixture()
        responses = [("missing", fixture), ("corrupt", fixture), ("valid", fixture)]
        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            self.fake_transport(responses) as transport,
        ):
            self.assertTrue(self.operation.transfer(DEVICE, job, set()))

        self.assertEqual(len(transport.commands), 3)
        markers = [re.search(r"__ANDROID_TAR_OK_[0-9a-f]{32}__", args[-1]).group()
                   for args in transport.commands]
        self.assertEqual(len(set(markers)), 3)
        self.assertEqual((self.root / job["name"]).read_bytes(), fixture.read_bytes())
        self.assertFalse((self.root / (job["name"] + ".partial")).exists())

    def test_partial_or_diagnostic_stream_never_commits(self):
        job, fixture = self.job_fixture()
        responses = [("partial", fixture), ("diagnostic", fixture), ("partial", fixture)]
        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            self.fake_transport(responses),
        ):
            self.assertFalse(self.operation.transfer(DEVICE, job, set()))

        self.assertTrue((self.root / (job["name"] + ".partial")).is_file())
        self.assertFalse((self.root / job["name"]).exists())
        self.assertFalse((self.operation.state / (job["name"] + ".json")).exists())
        self.assertFalse(self.operation.recover_completed(job))

    def test_receipt_before_archive_rename_can_recover_verified_partial(self):
        job, fixture = self.job_fixture()
        name = job["name"]
        partial = self.root / (name + ".partial")
        partial.write_bytes(fixture.read_bytes())
        record = self.operation.validate_archive(partial, job, set())
        (self.operation.state / (name + ".json")).write_text(json.dumps(record), encoding="utf-8")
        self.assertTrue(self.operation.recover_completed(job))
        self.assertEqual((self.root / name).read_bytes(), fixture.read_bytes())
        self.assertFalse(partial.exists())

    def test_receipt_mismatch_never_reuses_corrupted_final_archive(self):
        job, fixture = self.job_fixture()
        name = job["name"]
        final = self.root / name
        final.write_bytes(fixture.read_bytes())
        record = self.operation.validate_archive(final, job, set())
        (self.operation.state / (name + ".json")).write_text(json.dumps(record), encoding="utf-8")
        with final.open("r+b") as output:
            output.write(b"changed")

        self.assertFalse(self.operation.recover_completed(job))
        self.assertFalse(final.exists())
        self.assertEqual(len(list(self.root.glob(name + ".unverified-*"))), 1)

    def test_resume_reuses_verified_archive_even_after_relocation(self):
        prior, fixture = self.job_fixture()
        pending, next_fixture = self.job_fixture(2, folder="Pictures", filename="sunset.jpg")
        prior, pending = self.plan_for_jobs(prior, pending)["jobs"]
        with self.fake_transport([("valid", fixture)]) as first_run:
            def disconnect_after_first_archive(expected=None):
                if first_run.commands:
                    raise backup.OfflineError("synthetic USB interruption")
                return DEVICE

            with patch.object(self.operation, "wait_usb", side_effect=disconnect_after_first_archive):
                self.assertFalse(self.operation.backup({}))
        self.assertEqual(len(first_run.commands), 1)
        summary = json.loads(self.operation.summary_path.read_text("utf-8"))
        self.assertEqual(summary["verified"], [prior["name"]])
        self.assertEqual(summary["pending"], [pending["name"]])

        self.operation.archives.mkdir(exist_ok=True)
        prior_final = self.root / prior["name"]
        relocated = self.operation.archives / prior["name"]
        prior_final.rename(relocated)

        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            self.fake_transport([("valid", next_fixture)]) as second_run,
        ):
            self.assertTrue(self.operation.backup({}))
        self.assertEqual(len(second_run.commands), 1)
        self.assertIn("Pictures", shlex.split(second_run.commands[0][-1]))
        self.assertEqual(relocated.read_bytes(), fixture.read_bytes())

    def test_wrong_device_cannot_resume_saved_plan(self):
        job, _ = self.job_fixture()
        self.plan_for_jobs(job)

        def fake_adb(args, **kwargs):
            replies = {
                ("devices", "-l"): b"List of devices attached\nOTHER-SYNTHETIC-USB device usb:1-1 transport_id:22\n",
                ("-d", "get-serialno"): b"OTHER-SYNTHETIC-USB\n",
            }
            return subprocess.CompletedProcess(args, 0, stdout=replies[tuple(args[1:])], stderr=b"")

        with (
            patch.object(backup.subprocess, "run", side_effect=fake_adb),
            patch.object(backup, "RECONNECT_SECONDS", 0.1),
            patch.object(backup.time, "sleep", side_effect=lambda _: REAL_SLEEP(0.01)),
            patch.object(self.operation, "transfer") as transfer,
        ):
            with self.assertRaisesRegex(RuntimeError, r"(?i)(device|USB)"):
                self.operation.backup({})
        transfer.assert_not_called()

    def test_explicit_device_disambiguates_two_authorized_usb_phones(self):
        explicit = self.enterContext(backup.Backup(self.scratch / "selected", "synthetic-adb", device=DEVICE))
        devices = (
            b"List of devices attached\n"
            b"FIRST-SYNTHETIC-USB device usb:1-1 transport_id:5\n"
            b"SYNTHETIC-USB device usb:1-2 transport_id:6\n"
            b"wireless.example:5555 device transport_id:7\n"
        )

        def fake_adb(args, **kwargs):
            self.assertEqual(args[1:], ["devices", "-l"])
            return subprocess.CompletedProcess(args, 0, stdout=devices, stderr=b"")

        with patch.object(backup.subprocess, "run", side_effect=fake_adb):
            self.assertEqual(explicit.wait_usb(), DEVICE)

    def test_native_usb_fallback_without_usb_column_uses_transport_id(self):
        requests = []

        def fake_adb(args, **kwargs):
            operation = tuple(args[1:])
            requests.append(operation)
            responses = {
                ("devices", "-l"): b"List of devices attached\nSYNTHETIC-USB device transport_id:17\n",
                ("-d", "get-serialno"): b"SYNTHETIC-USB\n",
            }
            return subprocess.CompletedProcess(args, 0, stdout=responses[operation], stderr=b"")

        with patch.object(backup.subprocess, "run", side_effect=fake_adb):
            self.assertEqual(self.operation.wait_usb(), DEVICE)
        self.assertEqual(requests, [("devices", "-l"), ("-d", "get-serialno")])
        self.assertEqual(self.operation.target(DEVICE), ["-t", "17"])

    def test_inventory_exec_out_probes_capabilities_and_checks_terminal_marker(self):
        requests = []
        root = b"drwxrwx---\x004096\x00/sdcard\x00"
        everything = root + b"-rw-rw----\x005\x00/sdcard/plain.txt\x00"

        def child_response(args, **kwargs):
            self.assertIn("exec-out", args)
            command = args[-1]
            requests.append(command)
            attempt_marker = re.search(r"__ANDROID_READ_OK_[0-9a-f]{32}__", command).group().encode()
            payload = root if "-maxdepth 0" in command else everything
            return subprocess.CompletedProcess(args, 0, stdout=payload + attempt_marker, stderr=b"")

        with patch.object(backup.subprocess, "run", side_effect=child_response):
            self.assertEqual(self.operation.inventory(DEVICE), {"": ("d", 4096), "plain.txt": ("-", 5)})
        self.assertIn("command -v tar", requests[0])
        self.assertIn("-maxdepth 0", requests[0])
        self.assertNotIn("-maxdepth", requests[1])

        result_without_marker = subprocess.CompletedProcess([], 0, stdout=root, stderr=b"")
        with patch.object(backup.subprocess, "run", return_value=result_without_marker):
            with self.assertRaisesRegex(RuntimeError, r"(?i)(phone.*provide|finish cleanly)"):
                self.operation.inventory(DEVICE)

    def plan_for_jobs(self, *jobs):
        inventory = {"": ("d", 4096)}
        for job in jobs:
            for name in job["expected"]:
                size = job["expected_files"].get(name)
                inventory[name] = ("d", 4096) if size is None else ("-", size)
        with patch.object(self.operation, "inventory", return_value=inventory):
            return self.operation.make_plan(DEVICE, {})

    def test_corrupt_plan_cannot_choose_archive_outside_backup_root(self):
        job, _ = self.job_fixture()
        plan = self.plan_for_jobs(job)
        plan["jobs"][0]["name"] = "../escaped.tar"
        self.operation.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            patch.object(self.operation, "transfer") as transfer,
        ):
            with self.assertRaises(RuntimeError):
                self.operation.backup({})
        transfer.assert_not_called()
        self.assertFalse((self.root.parent / "escaped.tar").exists())

    def test_archive_rejects_excluded_unsafe_and_duplicate_entries(self):
        job, fixture = self.job_fixture()
        expected = job["expected"][-1]
        for name, exclusions in [
            ("Documents/private.dat", {"Documents/private.dat"}),
            ("Documents/../outside.txt", set()),
            (expected, set()),
        ]:
            with self.subTest(name=name):
                write_tar(fixture, [(expected, BINARY), (name, BINARY)], ["Documents"])
                with self.assertRaises(RuntimeError):
                    self.operation.validate_archive(fixture, job, exclusions)

    def test_archive_rejects_data_after_end_of_archive(self):
        job, fixture = self.job_fixture()
        with fixture.open("ab") as output:
            output.write(b"x" * 512 + bytes(1024))
        with self.assertRaises(RuntimeError):
            self.operation.validate_archive(fixture, job, set())

    def test_archive_rejects_file_size_changes_and_new_paths_after_planning(self):
        job, fixture = self.job_fixture()
        entry = job["expected"][-1]
        for contents in [
            [(entry, BINARY + b"changed")],
            [(entry, BINARY), ("Documents/new.dat", BINARY)],
        ]:
            with self.subTest(contents=len(contents)):
                write_tar(fixture, contents, ["Documents"])
                with self.assertRaises(RuntimeError):
                    self.operation.validate_archive(fixture, job, set())

    def test_existing_legacy_plan_and_archive_prefix_remain_readable(self):
        job, fixture = self.job_fixture(filename="old-report.txt")
        job["name"] = "redmi-20000101-000000-0001.tar"
        job.pop("expected_files")
        previous_root = self.scratch / "legacy"
        previous_state = previous_root / "_redmi_usb_backup"
        previous_state.mkdir(parents=True)
        plan = dict(version=2, serial=DEVICE, created="20000101-000000", excluded=[],
                    original_kib=8, selected_kib=8, jobs=[job])
        (previous_state / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        archive = previous_root / job["name"]
        archive.write_bytes(fixture.read_bytes())
        with backup.Backup(previous_root, "synthetic-adb") as previous:
            self.assertEqual(previous.state, previous_state)
            receipt = previous.validate_archive(archive, job, set())
            (previous_state / (job["name"] + ".json")).write_text(json.dumps(receipt), encoding="utf-8")
            with patch.object(previous, "wait_usb", return_value=DEVICE), patch.object(previous, "transfer") as transfer:
                self.assertTrue(previous.backup())
            transfer.assert_not_called()

    def test_offline_cli_status_and_verify_run_without_adb(self):
        desired, fixture = self.job_fixture()
        job = self.plan_for_jobs(desired)["jobs"][0]
        archive = self.root / job["name"]
        archive.write_bytes(fixture.read_bytes())
        receipt = self.operation.validate_archive(archive, job, set())
        (self.operation.state / (job["name"] + ".json")).write_text(json.dumps(receipt), encoding="utf-8")
        with patch.object(self.operation, "wait_usb", return_value=DEVICE):
            self.assertTrue(self.operation.backup({}))
        self.operation.lock.close()

        for command in ("status", "verify"):
            result = subprocess.run(
                [sys.executable, backup.__file__, command, "--dest", str(self.root),
                 "--adb", str(self.scratch / "nonexistent-adb.exe")],
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))

    def test_destination_lock_rejects_another_active_operation(self):
        with self.assertRaisesRegex(RuntimeError, r"(?i)(another|lock|busy)"):
            with backup.Backup(self.root, "synthetic-adb"):
                self.fail("A second process acquired the existing destination lock")

    def test_insufficient_disk_space_never_starts_adb_stream(self):
        job, _ = self.job_fixture()
        with (
            patch.object(self.operation, "wait_usb", return_value=DEVICE),
            patch.object(backup.shutil, "disk_usage", return_value=SimpleNamespace(free=0)),
            patch.object(backup.subprocess, "Popen") as process,
        ):
            with self.assertRaisesRegex(RuntimeError, r"(?i)(insufficient|space|storage)"):
                self.operation.transfer(DEVICE, job, set())
        process.assert_not_called()

    def test_selection_partitions_parent_and_supplement_avoids_main_contents(self):
        inventory = {
            "": ("d", 4096), "Documents": ("d", 4096), "Documents/note.txt": ("-", 4),
            "Documents/cache": ("d", 4096), "Documents/cache/offline.dat": ("-", 4),
            "DCIM": ("d", 4096), "DCIM/sunset.jpg": ("-", 4),
        }
        profile = {"exclude": ["Documents/cache"]}
        with patch.object(self.operation, "inventory", return_value=inventory):
            plan = self.operation.make_plan(DEVICE, profile)

        archived = {path for job in plan["jobs"] for path in job["expected"]}
        self.assertEqual(archived, {"DCIM", "DCIM/sunset.jpg", "Documents/note.txt"})
        self.assertFalse(any("Documents" in job["paths"] for job in plan["jobs"]))
        self.assertEqual({name: size for job in plan["jobs"] for name, size in job["expected_files"].items()},
                         {"DCIM/sunset.jpg": 4, "Documents/note.txt": 4})
        supplement = self.open_backup(self.scratch / "supplement")
        with patch.object(supplement, "inventory", return_value=inventory):
            extra = supplement.make_plan(DEVICE, {}, self.operation.plan_path)
        self.assertEqual({path for job in extra["jobs"] for path in job["expected"]},
                         {"Documents/cache", "Documents/cache/offline.dat"})


if __name__ == "__main__":
    unittest.main()
