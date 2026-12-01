"""Inventory parsing and deterministic archive job selection."""

import collections
import fnmatch
import hashlib
import json
import posixpath
import shlex
import subprocess
import time
from functools import lru_cache


CHUNK_KIB = 256 * 1024
MAX_PATHS = 256
MAX_COMMAND = 12000


def safe_relative(path):
    if not isinstance(path, str) or "\0" in path or any(
        part in ("", ".", "..") for part in path.split("/")
    ):
        raise RuntimeError(f"Unsafe Android relative path: {path!r}")
    return path


def covered(path, roots):
    while path:
        if path in roots:
            return True
        path = posixpath.dirname(path)
    return False


def parse_inventory(raw):
    """Parse Toybox find %M, %s and %p records without splitting filenames."""
    fields = raw.split(b"\0")
    if not fields or fields.pop() != b"" or len(fields) % 3:
        raise RuntimeError("Invalid NUL-delimited Android inventory.")
    entries = {}
    for mode, size, remote_name in zip(fields[::3], fields[1::3], fields[2::3]):
        if not (len(mode) == 10 and mode[0:1] in b"-dlbcps" and size.isdigit()):
            raise RuntimeError("Unexpected type or size in Android inventory.")
        name = remote_name.decode("utf-8")
        if name in ("/sdcard", "/sdcard/"):
            path = ""
        elif name.startswith("/sdcard/"):
            path = safe_relative(name[len("/sdcard/"):])
        else:
            raise RuntimeError("Android inventory entry fell outside /sdcard.")
        if path in entries:
            raise RuntimeError(f"Duplicate Android inventory path: {path!r}")
        entries[path] = (chr(mode[0]), int(size))
    if "" not in entries or entries[""][0] != "d":
        raise RuntimeError("Android inventory is missing a readable /sdcard directory.")
    for path in entries:
        if path and entries.get(posixpath.dirname(path), (None,))[0] != "d":
            raise RuntimeError(f"Missing directory in Android inventory for {path!r}.")
    return entries


def load_profile(data):
    keys = {"exclude", "exclude_globs", "exclude_app_caches", "archive_command_budget"}
    if not isinstance(data, dict) or data.keys() - keys:
        raise RuntimeError("Profile must be an object with supported policy and batching fields.")
    result = {}
    for key in ("exclude", "exclude_globs"):
        paths = data.get(key, [])
        if not isinstance(paths, list):
            raise RuntimeError(f"Profile {key} must be a list.")
        result[key] = sorted({safe_relative(path) for path in paths})
    caches = data.get("exclude_app_caches", False)
    if not isinstance(caches, bool):
        raise RuntimeError("Profile exclude_app_caches must be true or false.")
    result["exclude_app_caches"] = caches
    budget = data.get("archive_command_budget", MAX_COMMAND)
    if type(budget) is not int or not 4096 <= budget <= 20000:
        raise RuntimeError("Profile archive_command_budget must be an integer from 4096 to 20000.")
    result["archive_command_budget"] = budget
    return result


def glob_matches(path, pattern):
    names = path.split("/")
    parts = pattern.split("/")

    @lru_cache(maxsize=None)
    def match(i, j):
        if j == len(parts):
            return i == len(names)
        if parts[j] == "**":
            return match(i, j + 1) or i < len(names) and match(i + 1, j)
        return i < len(names) and fnmatch.fnmatchcase(names[i], parts[j]) and match(i + 1, j + 1)

    return match(0, 0)


def make_archive_plan(serial, profile, entries, supplement=None):
    # Measure logical regular-file bytes. Each directory inherits the
    # subtotal of its children for split decisions and plan estimates.
    children = collections.defaultdict(list)
    byte_counts = {path: size if kind == "-" else 0 for path, (kind, size) in entries.items()}
    for path in sorted(entries, key=lambda path: (path.count("/"), bool(path)), reverse=True):
        if path:
            parent = posixpath.dirname(path)
            children[parent].append(path)
            byte_counts[parent] += byte_counts[path]

    excluded = set(profile["exclude"])
    excluded.update(path for path in entries if path and any(
        glob_matches(path, pattern) for pattern in profile["exclude_globs"]
    ))
    if profile["exclude_app_caches"]:
        for app in children["Android/data"]:
            excluded.update((app + "/cache", app + "/code_cache"))

    selection_roots = [""]
    original_plan_digest = None
    if supplement is not None:
        if not isinstance(supplement, dict) or supplement.get("version") not in (2, 3):
            raise RuntimeError("Unsupported supplementary source plan.")
        if supplement.get("serial") != serial:
            raise RuntimeError("Supplementary source device mismatch.")
        prior = supplement.get("excluded")
        if not isinstance(prior, list):
            raise RuntimeError("Supplementary source plan has no exclusion list.")
        wanted = {safe_relative(path) for path in prior}
        wanted = {path for path in wanted if path in entries and not covered(path, excluded)}
        selection_roots = sorted(path for path in wanted if not covered(posixpath.dirname(path), wanted))
        original_plan_digest = hashlib.sha256(
            json.dumps(supplement, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    ancestors = {""}
    for path in excluded:
        while path:
            path = posixpath.dirname(path)
            ancestors.add(path)

    def descendants(path):
        yield path
        for child in children.get(path, ()):
            yield from descendants(child)

    units = []

    def select(path):
        if path in excluded:
            return
        if children.get(path) and (path in ancestors or byte_counts[path] > CHUNK_KIB * 1024):
            for child in sorted(children[path]):
                select(child)
        elif path:
            units.append(path)

    for path in selection_roots:
        select(path)

    def priority(path):
        if path == "Documents" or path.startswith("Documents/"):
            return (0, path)
        if not path.startswith("Android/"):
            return (1, path)
        if path.startswith("Android/media/"):
            return (2, path)
        return (3, path)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    jobs = []
    batch = []
    batch_bytes = 0
    command_size = 0

    def flush_batch():
        nonlocal batch_bytes, command_size
        if not batch:
            return
        members = sorted({child for path in batch for child in descendants(path)})
        for path in members:
            if entries[path][0] not in ("d", "-"):
                raise RuntimeError(f"Unsupported source entry {path!r}. Review the profile and explicitly exclude it if appropriate.")
        jobs.append({
            "name": f"android-backup-{stamp}-{len(jobs) + 1:04d}.tar",
            "paths": batch.copy(),
            "kib": (batch_bytes + 1023) // 1024,
            "expected": members,
            "expected_files": {path: entries[path][1] for path in members if entries[path][0] == "-"},
        })
        batch.clear()
        batch_bytes = command_size = 0

    for path in sorted(units, key=priority):
        quoted = shlex.quote(path)
        # Leave room for adb arguments, the TAR command and the completion marker.
        cost = max(len(subprocess.list2cmdline([quoted]).encode("utf-16-le")) // 2,
                   len(quoted.encode("utf-8"))) + 1
        budget = profile["archive_command_budget"]
        if cost > budget:
            raise RuntimeError(f"Single inventory path exceeds the command limit: {path!r}")
        size = byte_counts[path]
        if batch and (batch_bytes + size > CHUNK_KIB * 1024
                      or len(batch) >= MAX_PATHS or command_size + cost > budget):
            flush_batch()
        batch.append(path)
        batch_bytes += size
        command_size += cost
        if path == "Documents":
            flush_batch()
    flush_batch()
    if not jobs:
        raise RuntimeError("No accessible files or directories matched the backup selection.")

    return {
        "version": 3,
        "serial": serial,
        "created": stamp,
        "original_kib": (byte_counts[""] + 1023) // 1024,
        "selected_kib": sum(job["kib"] for job in jobs),
        "excluded": sorted(excluded),
        "profile": profile,
        "selection_roots": selection_roots,
        "supplement_origin": original_plan_digest,
        "jobs": jobs,
    }
