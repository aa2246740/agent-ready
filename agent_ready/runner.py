"""Run one shell command with a hard timeout and keep its complete output.

Adapted from v1 agent_readiness/cli.py `_run_captured` (project-authored,
Apache-2.0). Differences: the environment is passed in explicitly (no
inheritance), and the full output goes to a log file instead of a
head/tail window, because pass lists are parsed from the whole stream.
"""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
from pathlib import Path
from typing import Dict, NamedTuple

TIMEOUT_EXIT = 124


class RunResult(NamedTuple):
    exit_code: int
    timed_out: bool
    elapsed_s: float
    log: Path


def _kill_group(process: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        process.poll()
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        if sig == signal.SIGTERM:
            time.sleep(0.1)


def run_shell(command: str, cwd: Path, env: Dict[str, str], timeout_s: float, log: Path,
              open_log=None) -> RunResult:
    """`/bin/sh -c command` in its own process group; stdout+stderr written to `log` (truncated first)."""
    started = time.monotonic()
    deadline = started + timeout_s
    env = dict(env, PWD=str(cwd))
    timed_out = False
    with (open_log(log) if open_log else open(log, "wb")) as sink:
        process = subprocess.Popen(
            ["/bin/sh", "-c", command], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map() or process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    _kill_group(process)
                    process.wait()
                    drain_deadline = time.monotonic() + 0.1
                    while time.monotonic() < drain_deadline:
                        try:
                            chunk = os.read(process.stdout.fileno(), 65536)
                        except BlockingIOError:
                            break
                        if not chunk:
                            break
                        sink.write(chunk)
                    break
                if not selector.get_map():
                    try:
                        process.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:
                        pass
                    continue
                for key, _ in selector.select(remaining):
                    try:
                        chunk = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        sink.write(chunk)
        process.stdout.close()
        code = process.wait()
    if timed_out:
        code = TIMEOUT_EXIT
    elif code < 0:
        code = 128 - code
    return RunResult(code, timed_out, round(time.monotonic() - started, 3), log)
