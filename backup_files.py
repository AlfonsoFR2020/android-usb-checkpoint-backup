"""Verified archive reconstruction and offline maintenance."""

import hashlib
import json
import math
import os
import re
import shutil
import stat
import tarfile
import tempfile
import zlib
from pathlib import Path


BLOCK = 4 * 1024 * 1024
SAMPLE = 128 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
SHORT_ALIAS = re.compile(r"[^.]{1,6}~[0-9]+(?:\.[^.]{1,3})?", re.IGNORECASE)


def io_path(path):
    """Use the Windows extended namespace for long, already checked paths."""
    if os.name == "nt" and len(str(path).encode("utf-16-le")) // 2 >= 240:
        name = str(path)
        if not name.startswith("\\\\?\\"):
            name = "\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name
        if len(name.encode("utf-16-le")) // 2 >= 32767:
            raise RuntimeError("The mapped path exceeds the Windows path limit. Use a shorter destination.")
        return Path(name)
    return path


def guarded_path(root, target):
    """Reject paths outside root or through a symlink, junction or reparse point."""
    try:
        relative = target.relative_to(root)
    except ValueError:
        raise RuntimeError("Path is outside the backup destination.") from None
    if ".." in relative.parts:
        raise RuntimeError("Path is outside the backup destination.")

    current = root
    for component in ("", *relative.parts):
        if component:
            current = current / component
        try:
            info = io_path(current).lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("Symbolic link, junction or reparse point encountered: " + str(current))
    return target


def read_json(path):
    return json.loads(io_path(path).read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path = io_path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".metadata-", suffix=".tmp",
            mode="w", encoding="utf-8", delete=False,
        ) as writer:
            temporary = Path(writer.name)
            json.dump(data, writer, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def digest(stream, output=None):
    checksum = hashlib.sha256()
    size = 0
    while block := stream.read(BLOCK):
        checksum.update(block)
        size += len(block)
        if output is not None:
            output.write(block)
    return checksum.hexdigest(), size


def file_digest(path):
    with io_path(path).open("rb") as stream:
        return digest(stream)


def path_parts(name):
    if not isinstance(name, str) or "\0" in name:
        raise RuntimeError("Invalid archive path.")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise RuntimeError("Unsafe archive path: " + repr(name))
    return parts


def windows_name(name):
    try:
        units = len(name.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        return False
    return (
        0 < units <= 255
        and not name.endswith((" ", "."))
        and not any(ch in '<>:"/\\|?*' or ord(ch) < 32 for ch in name)
        and not os.path.isreserved(name)
        and not SHORT_ALIAS.fullmatch(name)
    )


def normalise_paths(names):
    """Map all paths together, preserving usable names and stable parent mappings."""
    by_parent = {}
    for path in names:
        parent = ""
        for component in path_parts(path):
            by_parent.setdefault(parent, set()).add(component)
            parent = f"{parent}/{component}" if parent else component

    mapped = {"": ""}
    for parent in sorted(by_parent, key=lambda name: (name.count("/"), name)):
        occupied = set()
        children = sorted(by_parent[parent])
        renamed = []
        for part in children:
            original = f"{parent}/{part}" if parent else part
            if windows_name(part) and part.casefold() not in occupied:
                occupied.add(part.casefold())
                mapped[original] = f"{mapped[parent]}/{part}" if parent else part
            else:
                renamed.append((original, part))
        for original, part in renamed:
            readable = re.sub(r"[^a-zA-Z0-9_-]+", "_", part)[:80].strip("_") or "name"
            fingerprint = hashlib.sha256(original.encode("utf-8", "surrogatepass")).hexdigest()
            stem = f"{readable}__android_{fingerprint[:16]}"
            candidate = stem
            index = 1
            while candidate.casefold() in occupied:
                candidate = f"{stem}_{index}"
                index += 1
            occupied.add(candidate.casefold())
            mapped[original] = f"{mapped[parent]}/{candidate}" if parent else candidate
    del mapped[""]
    return mapped


def tar_member_path(member):
    if not (member.isdir() or member.isreg()):
        raise RuntimeError("Unsupported archive member type: " + repr(member.name))
    name = member.name.rstrip("/") if member.isdir() else member.name
    path_parts(name)
    if member.isreg() and member.size < 0:
        raise RuntimeError("Invalid archive member size.")
    return name


def compression_sample(archives):
    sampled = compressed = 0
    for archive in archives:
        archive = io_path(archive)
        length = archive.stat().st_size
        with archive.open("rb") as stream:
            for offset in range(0, length, BLOCK):
                stream.seek(offset)
                sample = stream.read(SAMPLE)
                sampled += len(sample)
                compressed += len(zlib.compress(sample, 3))
    return max(0, 100 * (1 - compressed / sampled)) if sampled else 0


def set_mtime(path, timestamp):
    try:
        if math.isfinite(timestamp):
            os.utime(path, (timestamp, timestamp))
    except (OSError, OverflowError, ValueError):
        # A foreign timestamp need not be representable on the host filesystem.
        pass


class FileOperations:
    def checked(self, path):
        return io_path(guarded_path(self.root, path))

    def output_path(self, relative):
        parts = path_parts(relative)
        if not all(windows_name(part) for part in parts):
            raise RuntimeError("Unsafe mapped Windows path: " + repr(relative))
        return self.checked(self.output.joinpath(*parts))

    def planned_names(self):
        self.checked(self.plan_path)
        # A run summary can be stale after a crash. Receipts and archives are
        # checked by callers, or replaced by verified extraction and cleanup records.
        return [self.archive_name(job) for job in self.read_plan()["jobs"]]

    def load_verified_archives(self):
        archives = []
        for name in self.planned_names():
            archive = self.locate_archive(name)
            self.checked(archive)
            self.checked(self.state / (name + ".json"))
            if not self.receipt_matches(archive, name):
                raise RuntimeError("Archive integrity check failed: " + name)
            archives.append(archive)
        return archives

    def extraction_tree(self, archives):
        entries = {}
        for archive in archives:
            with tarfile.open(self.checked(archive), "r:") as tar:
                seen = set()
                for member in tar:
                    name = tar_member_path(member)
                    if name in seen:
                        raise RuntimeError("Duplicate archive member: " + repr(name))
                    seen.add(name)
                    entry = (archive.name, member.size if member.isreg() else None)
                    old = entries.setdefault(name, entry)
                    if old != entry and not (old[1] is None and entry[1] is None):
                        raise RuntimeError("Duplicate file or folder conflict: " + repr(name))
        mapping = normalise_paths(entries)
        todo = 0
        for original, mapped in mapping.items():
            parent = original.rpartition("/")[0]
            if entries.get(parent, (None, None))[1] is not None:
                raise RuntimeError("A file is also used as a parent directory: " + repr(parent))
            path = self.output_path(mapped)
            size = entries.get(original, (None, None))[1]
            if size is None:
                if path.exists() and not path.is_dir():
                    raise RuntimeError("Destination directory conflicts with a file: " + repr(mapped))
                continue
            if path.exists():
                if not path.is_file() or path.stat().st_size != size:
                    raise RuntimeError("Existing file differs from its archive: " + repr(mapped))
            else:
                todo += size
        return entries, mapping, todo

    def extract_file(self, stream, member, target):
        if target.exists():
            expected = digest(stream)
            actual = file_digest(target)
            if expected != actual or actual[1] != member.size:
                raise RuntimeError("Existing file differs from its archive: " + str(target))
            return actual, True

        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.checked(self.staging), prefix="extract-", suffix=".partial", delete=False
            ) as output:
                temporary = Path(output.name)
                expected = digest(stream, output)
                output.flush()
                os.fsync(output.fileno())
            actual = file_digest(temporary)
            if expected != actual or actual[1] != member.size:
                raise RuntimeError("Extracted file verification failed: " + str(target))
            set_mtime(temporary, member.mtime)
            if os.name == "nt":
                # Windows rename is atomic within this volume and fails if target exists.
                os.rename(temporary, target)
            else:
                # Keeps synthetic tests safe even on POSIX, where rename overwrites.
                os.link(temporary, target)
            return actual, False
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def extract(self):
        if self.checked(self.cleanup_path).exists():
            raise RuntimeError("Archive cleanup has started. Use verify or restore-plan.")
        archives = self.load_verified_archives()
        entries, mapping, todo = self.extraction_tree(archives)
        if shutil.disk_usage(self.checked(self.root)).free < todo:
            raise RuntimeError("Insufficient disk space for the remaining extraction.")
        for directory in (self.output, self.staging, self.archives):
            self.checked(directory).mkdir(parents=True, exist_ok=True)
        changed = {original: mapped for original, mapped in mapping.items() if original != mapped}
        write_json(self.checked(self.mapping_path), {"version": 1, "mapping": changed})
        report = {"complete": False, "archives_verified": len(archives)}
        write_json(self.checked(self.report_path), report)
        compression = compression_sample(archives)
        files = {}
        timestamps = {}
        reused = 0
        for archive in archives:
            self.log("Extracting " + archive.name)
            with tarfile.open(self.checked(archive), "r:") as tar:
                for member in tar:
                    original = tar_member_path(member)
                    kind = entries.get(original, (None, None))[1]
                    if member.isreg() and kind != member.size:
                        raise RuntimeError("Archive changed during extraction.")
                    mapped = mapping[original]
                    target = self.output_path(mapped)
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                        timestamps[mapped] = member.mtime
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    stream = tar.extractfile(member)
                    if stream is None:
                        raise RuntimeError("Cannot read archive member: " + repr(original))
                    with stream:
                        (sha, size), existed = self.extract_file(stream, member, target)
                    files[original] = {"path": mapped, "sha256": sha, "bytes": size, "archive": archive.name}
                    reused += existed

        for mapped in sorted(timestamps, key=lambda name: name.count("/"), reverse=True):
            set_mtime(self.output_path(mapped), timestamps[mapped])
        total = sum(record["bytes"] for record in files.values())
        manifest = {
            "version": 1, "complete": True, "files": files,
            "directories": {original: mapped for original, mapped in mapping.items() if original not in files},
            "archives": [path.name for path in archives], "verified_bytes": total,
        }
        write_json(self.checked(self.manifest_path), manifest)
        for archive in archives:
            target = self.archives / archive.name
            if archive != target:
                if self.checked(target).exists():
                    raise RuntimeError("Archive destination conflict: " + archive.name)
                os.rename(self.checked(archive), self.checked(target))
        report.update(
            complete=True, archives_relocated=len(archives), files_extracted=len(files) - reused,
            files_reused=reused, bytes_verified=total, windows_mapped_paths=len(changed),
            estimated_compression_saving_percent=round(compression, 2),
        )
        write_json(self.checked(self.report_path), report)
        print(
            f"Extracted {len(files) - reused} files, reused {reused}, verified {total:,} bytes. "
            f"Sampled TAR compression savings: {compression:.1f}%.",
            flush=True,
        )

    def verify_extracted(self, announce=True):
        report_path = self.checked(self.report_path)
        manifest_path = self.checked(self.manifest_path)
        if not (report_path.is_file() and manifest_path.is_file()):
            raise RuntimeError("Extraction is incomplete. Run extract first.")
        report = read_json(report_path)
        manifest = read_json(manifest_path)
        names = self.planned_names()
        if (
            report.get("complete") is not True or manifest.get("complete") is not True
            or manifest.get("version") != 1 or manifest.get("archives") != names
            or report.get("archives_relocated") != len(names)
        ):
            raise RuntimeError("Extraction is incomplete or extraction records disagree.")
        total = 0
        occupied = set()
        for original, record in manifest["files"].items():
            path_parts(original)
            mapped = record["path"]
            if mapped.casefold() in occupied or record["archive"] not in names:
                raise RuntimeError("Invalid extracted-file manifest.")
            occupied.add(mapped.casefold())
            self.check_extracted_file(original, record)
            total += record["bytes"]
        directory_paths = set()
        for original, relative in manifest["directories"].items():
            path_parts(original)
            alias = relative.casefold()
            if alias in occupied or alias in directory_paths:
                raise RuntimeError("Invalid extracted-file manifest.")
            directory_paths.add(alias)
            if not self.output_path(relative).is_dir():
                raise RuntimeError("Missing extracted directory: " + repr(relative))
        if (
            total != manifest["verified_bytes"] or report.get("bytes_verified") != total
            or len(occupied) != report.get("files_extracted", 0) + report.get("files_reused", 0)
        ):
            raise RuntimeError("Extracted-file manifest counts disagree.")
        if announce:
            print(f"Verified {len(occupied)} extracted files and {total:,} bytes.", flush=True)
        return manifest

    def check_extracted_file(self, original, record):
        target = self.output_path(record["path"])
        if not target.is_file() or file_digest(target) != (record["sha256"], record["bytes"]):
            raise RuntimeError("Extracted file integrity failure: " + repr(original))

    def archive_receipt(self, name):
        record = read_json(self.checked(self.state / (name + ".json")))
        if type(record.get("bytes")) is not int or record["bytes"] < 1024 or not isinstance(
            record.get("sha256"), str
        ) or not SHA256.fullmatch(record["sha256"]):
            raise RuntimeError("Invalid archive receipt: " + name)
        return {"bytes": record["bytes"], "sha256": record["sha256"]}

    def cleanup_records(self, manifest):
        names = manifest["archives"]
        receipt_values = {name: self.archive_receipt(name) for name in names}
        path = self.checked(self.cleanup_path)
        identity = file_digest(self.checked(self.manifest_path))[0]
        if path.exists():
            journal = read_json(path)
            records = journal.get("archives")
            if journal.get("version") != 1 or journal.get("manifest_sha256") != identity or not isinstance(
                records, dict
            ) or set(records) != set(names):
                raise RuntimeError("Cleanup journal does not match the extracted-file manifest.")
            for name in names:
                record = records[name]
                if any(record.get(field) != value for field, value in receipt_values[name].items()) or record.get(
                    "phase"
                ) not in {"pending", "removing", "removed"}:
                    raise RuntimeError("Cleanup journal does not match the archive receipt: " + name)
            return journal
        return {
            "version": 1, "manifest_sha256": identity, "complete": False, "reclaimed_bytes": 0,
            "archives": {name: value | {"phase": "pending"} for name, value in receipt_values.items()},
        }

    def matching_cleanup_archives(self, manifest, journal, compare_files):
        expected = {}
        for original, record in manifest["files"].items():
            expected.setdefault(record["archive"], {})[original] = (record["sha256"], record["bytes"])
        for name, record in journal["archives"].items():
            path = self.checked(self.archives / name)
            if self.checked(self.root / name).exists():
                raise RuntimeError("Unexpected second archive at the backup root: " + name)
            if not path.exists():
                if record["phase"] == "pending":
                    raise RuntimeError("Archive missing without cleanup intent: " + name)
                continue
            if record["phase"] == "removed":
                raise RuntimeError("An archive recorded as removed exists again: " + name)
            if not path.is_file() or file_digest(path) != (record["sha256"], record["bytes"]):
                raise RuntimeError("Archive checksum mismatch: " + name)
            if compare_files:
                contents = {}
                with tarfile.open(path, "r:") as tar:
                    for member in tar:
                        original = tar_member_path(member)
                        if not member.isreg():
                            if original not in manifest["directories"]:
                                raise RuntimeError("Archived directory missing from the extraction manifest.")
                            continue
                        stream = tar.extractfile(member)
                        if stream is None or original in contents:
                            raise RuntimeError("Invalid TAR member during cleanup.")
                        with stream:
                            contents[original] = digest(stream)
                if contents != expected.get(name, {}):
                    raise RuntimeError("Archive and extracted-file manifest disagree: " + name)
            yield name, path

    def verify(self):
        if not self.checked(self.manifest_path).exists():
            archives = self.load_verified_archives()
            print(f"Verified {len(archives)} archive receipts.", flush=True)
            return
        manifest = self.verify_extracted()
        journal = self.cleanup_records(manifest)
        present = list(self.matching_cleanup_archives(manifest, journal, compare_files=False))
        print(f"Verified {len(present)} retained archive receipts.", flush=True)

    def cleanup(self, apply=False):
        manifest = self.verify_extracted()
        journal = self.cleanup_records(manifest)
        present = dict(self.matching_cleanup_archives(manifest, journal, compare_files=True))
        records = journal["archives"]
        reclaimable = sum(records[name]["bytes"] for name in present)
        print(f"Reclaimable archive bytes: {reclaimable:,}")
        if not apply:
            print("Preview only. Use cleanup --apply to delete these verified redundant TARs.")
            return
        path = self.checked(self.cleanup_path)
        backup_files = {}
        for original, record in manifest["files"].items():
            backup_files.setdefault(record["archive"], []).append((original, record))
        for name, record in records.items():
            if name in present:
                # The earlier TAR comparison established these are the archived bytes.
                for original, extracted in backup_files.get(name, ()):
                    self.check_extracted_file(original, extracted)
                record["phase"] = "removing"
                write_json(path, journal)
                self.checked(self.archives / name).unlink()
            record["phase"] = "removed"
            journal["reclaimed_bytes"] = sum(
                archive["bytes"] for archive in records.values() if archive["phase"] == "removed"
            )
            write_json(path, journal)
        journal["complete"] = True
        write_json(path, journal)
        print(f"Cleanup complete. Journal records {journal['reclaimed_bytes']:,} reclaimed bytes.")

    def restore_plan(self):
        manifest = self.verify_extracted(announce=False)
        print(json.dumps({
            "scope": "Read-only plan for Android shared storage",
            "directories": {"/sdcard/" + name: mapped for name, mapped in manifest["directories"].items()},
            "files": {
                "/sdcard/" + original: {
                    "extracted_path": record["path"], "bytes": record["bytes"], "sha256": record["sha256"]
                }
                for original, record in manifest["files"].items()
            },
        }, ensure_ascii=True, indent=2))
