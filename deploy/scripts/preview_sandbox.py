#!/usr/bin/env python3
"""Run a prepared Linux rootfs in a disposable user, PID and network namespace.

For trusted internal previews only. The operator supplies a fresh, private rootfs
and optional inherited listening sockets. No package installation, mounts or sudo.
"""

import argparse
import ctypes
import os
import resource
import subprocess
import sys
from pathlib import Path


def enter(root, command, memory_mb, processes, file_mb):
    """Enter the supplied root and drop privileges before executing any of its code."""
    if os.getpid() != 1 or os.getuid() != 0:
        raise SystemExit("private namespaces required")
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, close_fds=True)
    libc = ctypes.CDLL(None, use_errno=True)
    last = int(Path("/proc/sys/kernel/cap_last_cap").read_text())
    os.chdir(root)
    os.chroot(".")
    os.chdir("/")
    os.umask(0o077)
    for cap in range(last + 1):
        if libc.prctl(24, cap, 0, 0, 0):  # PR_CAPBSET_DROP
            raise OSError("cannot drop capability")
    if libc.prctl(38, 1, 0, 0, 0):  # PR_SET_NO_NEW_PRIVS
        raise OSError("cannot lock privileges")
    header = (ctypes.c_uint * 2)(0x20080522, 0)
    sets = (ctypes.c_uint * 6)()
    if libc.capset(header, sets):
        raise OSError("cannot clear capability sets")
    for key, value in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_AS, memory_mb * 1024**2),
        (resource.RLIMIT_NPROC, processes),
        (resource.RLIMIT_FSIZE, file_mb * 1024**2),
        (resource.RLIMIT_NOFILE, 512),
    ):
        resource.setrlimit(key, (value, value))
    os.execv(command[0], command)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--memory-mb", type=int, default=1024)
    parser.add_argument("--processes", type=int, default=256)
    parser.add_argument("--file-mb", type=int, default=64)
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    opts = parser.parse_args()
    root = opts.root.resolve(strict=True)
    if root == Path("/") or not opts.command or not opts.command[0].startswith("/"):
        parser.error("provide a private root and absolute executable inside it")
    if opts.inside:
        enter(root, opts.command, opts.memory_mb, opts.processes, opts.file_mb)
    else:
        os.execve("/usr/bin/unshare", [
            "unshare", "--user", "--map-root-user", "--net", "--pid", "--fork",
            "--kill-child=KILL", sys.executable, "-I", str(Path(__file__).resolve()),
            "--inside", *sys.argv[1:],
        ], {"PATH": "/usr/sbin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8"})


if __name__ == "__main__":
    main()
