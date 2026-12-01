"""Synthetic binary-output process used in the USB integration tests."""

import pathlib
import re
import sys


if __name__ == "__main__":
    mode, fixture, command = sys.argv[1:]
    marker = re.search(r"__ANDROID_TAR_OK_[0-9a-f]{32}__", command)
    if marker is None:
        sys.exit("The test transport expected a per-attempt TAR completion marker")

    data = pathlib.Path(fixture).read_bytes()
    if mode == "partial":
        data = data[:777]
    elif mode == "corrupt":
        data = b"\xff" + data
    elif mode == "diagnostic":
        sys.stderr.write("synthetic device diagnostic\n")
    elif mode not in {"valid", "missing"}:
        sys.exit("Unexpected synthetic response")

    sys.stdout.buffer.write(data)
    if mode in {"valid", "corrupt", "diagnostic"}:
        sys.stdout.buffer.write(marker.group().encode("ascii"))
