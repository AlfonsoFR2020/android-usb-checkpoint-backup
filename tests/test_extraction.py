import hashlib
import io
import json
import pathlib
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from backup_files import FileOperations, guarded_path, normalise_paths, windows_name


class FixtureBackup(FileOperations):
    def __init__(self, root, entries):
        self.root = root
        self.state = root / ".android-backup"
        self.archives = self.state / "archives"
        self.output = root / "shared-storage"
        self.staging = self.state / "extraction-staging"
        self.plan_path = self.state / "plan.json"
        self.summary_path = self.state / "summary.json"
        self.report_path = self.state / "extraction-report.json"
        self.mapping_path = self.state / "filename-mapping.json"
        self.manifest_path = self.state / "extracted-file-manifest.json"
        self.cleanup_path = self.state / "cleanup-status.json"
        self.state.mkdir()
        names = []
        for index, archive_entries in enumerate(entries, 1):
            name = f"android-backup-20000101-000000-{index:04}.tar"
            names.append(name)
            path = root / name
            with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as archive:
                for member_name, data in archive_entries:
                    info = tarfile.TarInfo(member_name)
                    if data is None:
                        info.type = tarfile.DIRTYPE
                        archive.addfile(info)
                    elif isinstance(data, tarfile.TarInfo):
                        archive.addfile(data)
                    else:
                        info.size = len(data)
                        archive.addfile(info, io.BytesIO(data))
            self.write_receipt(path)
        self.plan_path.write_text(json.dumps({"jobs": [{"name": n} for n in names], "excluded": []}))
        self.summary_path.write_text(json.dumps({"complete": True, "verified": names}))

    def write_receipt(self, path):
        record = {"bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        (self.state / (path.name + ".json")).write_text(json.dumps(record))

    def read_plan(self):
        return json.loads(self.plan_path.read_text())

    def archive_name(self, job):
        return job["name"]

    def locate_archive(self, name):
        relocated = self.archives / name
        return relocated if relocated.is_file() else self.root / name

    def receipt_matches(self, archive, name):
        if not archive.is_file():
            return False
        record = json.loads((self.state / (name + ".json")).read_text())
        return (archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest()) == (
            record["bytes"], record["sha256"]
        )

    def log(self, message):
        pass


class ExtractionTests(unittest.TestCase):
    def fixture(self, entries):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        return FixtureBackup(pathlib.Path(scratch.name), entries)

    def test_receipts_remain_verifiable_when_the_run_summary_is_stale(self):
        backup = self.fixture([[("keep.txt", b"archive")]])
        backup.summary_path.write_text('{"complete": false, "verified": []}')
        backup.verify()
        backup.extract()
        self.assertEqual((backup.output / "keep.txt").read_bytes(), b"archive")

    def test_windows_mapping_is_deterministic_and_case_distinct(self):
        names = ["docs/CON.txt", "docs/end. ", "docs/a", "docs/A", "docs/moon:☀",
                 "docs/space name.txt", "docs/" + "星" * 270, "docs/back\\slash"]
        a = normalise_paths(names)
        b = normalise_paths(reversed(names))
        self.assertEqual(a, b)
        self.assertEqual(a["docs/space name.txt"], "docs/space name.txt")
        self.assertEqual(len({name.casefold() for name in a.values()}), len(a))
        self.assertTrue(all(windows_name(name.rsplit("/", 1)[-1]) for name in a.values()))

    def test_verified_extract_resume_cleanup_and_post_cleanup_verify(self):
        data = bytes(range(256)) * 20
        backup = self.fixture([
            [("a/Docs", None), ("a/Docs/end.", data), ("a/Docs/NUL.txt", b"private synthetic")],
            [("a/docs/OTHER", b"second TAR")],
        ])
        backup.extract()
        manifest = json.loads(backup.manifest_path.read_text())
        mapped = manifest["files"]["a/Docs/end."]["path"]
        self.assertEqual((backup.output / mapped).read_bytes(), data)
        self.assertNotEqual(manifest["files"]["a/docs/OTHER"]["path"].split("/")[1],
                            mapped.split("/")[1])
        backup.extract()
        self.assertEqual(json.loads(backup.report_path.read_text())["files_reused"], 3)
        backup.verify()
        backup.cleanup()
        self.assertEqual(len(list(backup.archives.glob("*.tar"))), 2)
        self.assertFalse(backup.cleanup_path.exists())
        backup.cleanup(apply=True)
        self.assertFalse(list(backup.archives.glob("*.tar")))
        backup.verify()
        (backup.output / mapped).write_bytes(b"edited")
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            backup.verify()

    def test_conflicting_existing_file_is_untouched(self):
        backup = self.fixture([[("keep.txt", b"archive")]])
        backup.output.mkdir()
        target = backup.output / "keep.txt"
        target.write_bytes(b"present")
        with self.assertRaisesRegex(RuntimeError, "Existing file differs"):
            backup.extract()
        self.assertEqual(target.read_bytes(), b"present")
        self.assertFalse(backup.manifest_path.exists())

    def test_refuses_bad_archive_before_writing_any_output(self):
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "safe.txt"
        for entries in [[("safe.txt", b"x"), ("../outside.txt", b"x")],
                        [("safe.txt", b"x"), ("safe.txt", b"x")],
                        [("safe.txt", b"x"), ("link", link)],
                        [("a-file", b"x"), ("a-file/empty-directory", None)]]:
            with self.subTest(entries=entries):
                backup = self.fixture([entries])
                with self.assertRaises(RuntimeError):
                    backup.extract()
                self.assertFalse(backup.output.exists())

    def test_cleanup_rejects_modified_file_and_never_touches_unrelated_tar(self):
        backup = self.fixture([[("safe.txt", b"original")]])
        with self.assertRaisesRegex(RuntimeError, "Extraction is incomplete"):
            backup.cleanup(apply=True)
        backup.extract()
        unrelated = backup.archives / "unrelated.tar"
        unrelated.write_bytes(b"unrelated")
        target = backup.output / "safe.txt"
        target.write_bytes(b"modified")
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            backup.cleanup(apply=True)
        self.assertEqual(len(list(backup.archives.glob("*.tar"))), 2)
        target.write_bytes(b"original")
        backup.cleanup(apply=True)
        self.assertEqual(list(backup.archives.glob("*.tar")), [unrelated])

    def test_cleanup_recovers_if_interrupted_after_unlink_before_journal_update(self):
        backup = self.fixture([[("safe.txt", b"original")]])
        backup.extract()
        real_unlink = pathlib.Path.unlink

        def interrupt_after_delete(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            if path.suffix == ".tar":
                raise KeyboardInterrupt
            return result

        with patch.object(pathlib.Path, "unlink", interrupt_after_delete):
            with self.assertRaises(KeyboardInterrupt):
                backup.cleanup(apply=True)
        backup.verify()
        backup.cleanup(apply=True)
        cleanup = json.loads(backup.cleanup_path.read_text())
        self.assertTrue(cleanup["complete"])
        self.assertGreater(cleanup["reclaimed_bytes"], 0)

    def test_guard_rejects_unexpected_absolute_path_and_symlink_ancestor(self):
        backup = self.fixture([[("safe.txt", b"original")]])
        with self.assertRaisesRegex(RuntimeError, "outside"):
            guarded_path(backup.root, backup.root.parent / "outside")
        target = backup.root / "other"
        target.mkdir()
        link = backup.root / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest("Test host disallows creating symlinks.")
        with self.assertRaisesRegex(RuntimeError, "link|reparse"):
            guarded_path(backup.root, link / "file")

    def test_guard_rejects_windows_reparse_ancestor(self):
        backup = self.fixture([[("safe.txt", b"original")]])
        intermediate = backup.root / "some-directory"
        real_lstat = pathlib.Path.lstat

        def reparse_metadata(path, *args, **kwargs):
            if path == intermediate:
                return SimpleNamespace(
                    st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
                )
            return real_lstat(path, *args, **kwargs)

        with patch.object(pathlib.Path, "lstat", reparse_metadata):
            with self.assertRaisesRegex(RuntimeError, "reparse point"):
                guarded_path(backup.root, intermediate / "file")

    def test_restore_plan_is_machine_readable_and_preserves_original_paths(self):
        from contextlib import redirect_stdout

        backup = self.fixture([[("a/empty", None), ("a/NUL.txt", b"example")]])
        backup.extract()
        output = io.StringIO()
        with redirect_stdout(output):
            backup.restore_plan()
        plan = json.loads(output.getvalue())
        self.assertIn("/sdcard/a/empty", plan["directories"])
        self.assertNotEqual(plan["files"]["/sdcard/a/NUL.txt"]["extracted_path"], "a/NUL.txt")

    def test_missing_archive_without_cleanup_intent_fails_verification(self):
        backup = self.fixture([[("data.txt", b"example")]])
        backup.extract()
        next(backup.archives.glob("*.tar")).unlink()
        with self.assertRaisesRegex(RuntimeError, "missing without cleanup intent"):
            backup.verify()

    def test_apply_rechecks_extracted_file_after_cleanup_preflight(self):
        backup = self.fixture([[("data.txt", b"example")]])
        backup.extract()
        original_match = backup.matching_cleanup_archives

        def contents_change_after_preflight(*args, **kwargs):
            yield from original_match(*args, **kwargs)
            (backup.output / "data.txt").write_bytes(b"changed")

        with patch.object(backup, "matching_cleanup_archives", contents_change_after_preflight):
            with self.assertRaisesRegex(RuntimeError, "integrity"):
                backup.cleanup(apply=True)
        self.assertEqual(len(list(backup.archives.glob("*.tar"))), 1)

    def test_extract_long_full_path_and_oversized_component(self):
        long_name = "/".join(["a" * 75, "b" * 75, "c" * 75, "字" * 270])
        backup = self.fixture([[(long_name, b"example")]])
        backup.extract()
        manifest = json.loads(backup.manifest_path.read_text())
        mapped = manifest["files"][long_name]["path"]
        self.assertGreater(len(str(backup.output / mapped)), 260)
        self.assertEqual(backup.output_path(mapped).read_bytes(), b"example")
        backup.verify()


if __name__ == "__main__":
    unittest.main()
