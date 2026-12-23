"""A tiny stand-in for the docker/podman CLI used by the container driver tests.

It understands ``run`` and ``rm``: for ``run`` it parses the flags the driver emits,
resolves the bind mount matching the working directory, and executes the container
command on the host with the ``-e`` environment overrides. Every invocation is appended
to ``FAKE_RUNTIME_LOG`` when that path is set.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

FLAGS_WITH_VALUE = {"--name", "--network", "-v", "-w", "-e", "--entrypoint", "--memory"}
FLAGS_WITHOUT_VALUE = {"--rm", "-i", "-t", "-d"}


def _parse(argv: list[str]):
    mounts: dict[str, str] = {}
    env: dict[str, str] = {}
    workdir = ""
    entrypoint = ""
    name = ""
    network = ""
    index = 0
    options: list[str] = []
    while index < len(argv):
        token = argv[index]
        if token in FLAGS_WITH_VALUE:
            value = argv[index + 1] if index + 1 < len(argv) else ""
            if token == "-v":
                host, _, container = value.rpartition(":")
                mounts[container] = host
            elif token == "-e":
                key, _, val = value.partition("=")
                env[key] = val if _ else os.environ.get(key, "")
            elif token == "-w":
                workdir = value
            elif token == "--entrypoint":
                entrypoint = value
            elif token == "--name":
                name = value
            elif token == "--network":
                network = value
            options.extend([token, value])
            index += 2
            continue
        if token in FLAGS_WITHOUT_VALUE:
            options.append(token)
            index += 1
            continue
        if token.startswith("-"):
            options.append(token)
            index += 1
            continue
        break
    image = argv[index] if index < len(argv) else ""
    command = argv[index + 1 :]
    return {
        "options": options,
        "mounts": mounts,
        "env": env,
        "workdir": workdir,
        "entrypoint": entrypoint,
        "name": name,
        "network": network,
        "image": image,
        "command": command,
    }


def main() -> int:
    argv = sys.argv[1:]
    log_path = os.environ.get("FAKE_RUNTIME_LOG")
    if argv and argv[0] == "rm":
        if log_path:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"kind": "rm", "args": argv[1:]}) + "\n")
        return 0
    if not argv or argv[0] != "run":
        print("unsupported runtime command", file=sys.stderr)
        return 2
    parsed = _parse(argv[1:])
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": "run", **parsed}) + "\n")
    host_dir = parsed["mounts"].get(parsed["workdir"]) or ""
    env = dict(os.environ)
    env.update(parsed["env"])
    if parsed["entrypoint"] == "/bin/sh" and parsed["command"][:1] == ["-lc"]:
        completed = subprocess.run(
            parsed["command"][1],
            cwd=host_dir or None,
            env=env,
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    else:
        completed = subprocess.run(
            parsed["command"],
            cwd=host_dir or None,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    sys.stdout.write(completed.stdout)
    sys.stderr.write(completed.stderr)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
