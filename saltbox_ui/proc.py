"""Running a command so that it can neither hang this process nor fill its memory.

``subprocess.run`` has two gaps for a daemon that runs as root for months. It keeps all
the output, however much a container chose to log. And when its time limit passes it kills
the command and then waits for it to end, which a command stuck on a drive that stopped
answering never does. Here the output is capped, and a command that outlives its time is
killed and left behind.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field

MAX_OUTPUT = 32 * 1024 * 1024
CHUNK = 64 * 1024


@dataclass
class Done:
    returncode: int
    stdout: str
    stderr: str


@dataclass
class _Kept:
    """What is kept of one stream: its first ``limit`` bytes, or its last."""

    limit: int
    tail: bool
    chunks: deque[bytes] = field(default_factory=deque)
    size: int = 0
    cut: bool = False

    def add(self, chunk: bytes) -> None:
        self.chunks.append(chunk)
        self.size += len(chunk)
        while self.size > self.limit:
            self.cut = True
            extra = self.size - self.limit
            end = self.chunks[0] if self.tail else self.chunks[-1]
            if len(end) <= extra:
                self.chunks.popleft() if self.tail else self.chunks.pop()
                self.size -= len(end)
            else:
                if self.tail:
                    self.chunks[0] = end[extra:]
                else:
                    self.chunks[-1] = end[:-extra]
                self.size -= extra

    def text(self) -> str:
        data = b"".join(self.chunks)
        if self.cut and self.tail:  # the first line kept is most likely only part of one
            data = data[data.find(b"\n") + 1 :]
        return data.decode("utf-8", "replace")


def run(
    args: list[str],
    *,
    timeout: float,
    limit: int = MAX_OUTPUT,
    merge: bool = False,
    tail: bool = False,
) -> Done:
    """Run ``args`` and return its exit code and output.

    ``merge`` folds stderr into stdout. Output past ``limit`` bytes is dropped: the oldest
    with ``tail`` (a log, where the latest lines matter), otherwise the command is refused
    with ``OSError``, as half an answer would be misread. Raises ``OSError`` when it cannot
    start and ``subprocess.TimeoutExpired`` when it takes too long.
    """
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge else subprocess.PIPE,
    )
    streams = [stream for stream in (process.stdout, process.stderr) if stream is not None]
    kept = [_Kept(limit, tail) for _ in streams]

    def read(stream, into: _Kept) -> None:
        with contextlib.suppress(OSError, ValueError), stream:
            while chunk := stream.read1(CHUNK):
                into.add(chunk)
                if into.cut and not tail:
                    process.kill()
                    return

    readers = [
        threading.Thread(target=read, args=pair, daemon=True)
        for pair in zip(streams, kept, strict=True)
    ]
    for reader in readers:
        reader.start()
    try:
        for reader in readers:
            reader.join(max(0.0, deadline - time.monotonic()))
            if reader.is_alive():
                raise subprocess.TimeoutExpired(args, timeout)
        code = process.wait(max(0.1, deadline - time.monotonic()))
    except BaseException:
        process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(1)  # reaped if it ends; one stuck on a dead drive is left behind
        raise
    if not tail and any(stream.cut for stream in kept):
        raise OSError(f"{args[0]} printed more than {limit} bytes")
    return Done(code, kept[0].text(), "" if merge else kept[1].text())
