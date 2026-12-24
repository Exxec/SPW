"""The stack samples of a recording, read compactly through `spw/java/StackSamples.java` and the tooling JDK's own JFR reader."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Iterable, NamedTuple

from .jfr_events import ThreadIdentity

READER = Path(__file__).parent / "java" / "StackSamples.java"
TIMEOUT_SECONDS = 900
JAVA_SAMPLE, NATIVE_SAMPLE = "jdk.ExecutionSample", "jdk.NativeMethodSample"


class Sample(NamedTuple):
    kind: str
    thread: ThreadIdentity | None
    classes: tuple[str, ...]  # dotted, top frame first
    cut: bool  # the recording has only the top of this stack


class Reading(NamedTuple):
    samples: list[Sample]
    failure: str | None  # why there are no samples, or None
    closed: bool = True  # False: the game was killed, so what came after the last flush (a second by default) is missing
    lost: int = 0  # how often the recorder says it dropped data


def parse(lines: Iterable[str]) -> Reading:
    """The samples, or why they cannot be trusted. Without the END line and its count the output was cut."""
    classes: dict[str, str] = {}
    stacks: dict[str, tuple[bool, tuple[str, ...]]] = {"0": (False, ())}
    threads: dict[str, ThreadIdentity | None] = {"0": None}
    samples: list[Sample] = []
    ended, closed, lost = None, True, 0
    try:
        for line in lines:
            kind, *cells = line.rstrip("\r\n").split("\t")
            if kind == "C":
                classes[cells[0]] = cells[1].replace("/", ".")
            elif kind == "S":
                stacks[cells[0]] = (cells[1] == "1", tuple(classes[c] for c in cells[2].split(",") if c))
            elif kind == "T":
                threads[cells[0]] = (cells[2], int(cells[1]))
            elif kind == "E":
                cut, names = stacks[cells[2]]
                samples.append(Sample(cells[0], threads[cells[1]], names, cut))
            elif kind == "END":
                ended, closed, lost = int(cells[0]), cells[1] == "closed", int(cells[2])
            elif kind:
                raise ValueError(f"unknown line kind {kind!r}")
    except (IndexError, KeyError, ValueError):
        return Reading([], "stack_reader_output_unparseable")
    return Reading(samples, None, closed, lost) if ended == len(samples) else Reading([], "stack_reader_output_incomplete")


def read_samples(java: Path, recording: Path) -> Reading:
    """Never raises for a bad recording or tool: no samples and a short reason instead, as `read_events_with_status`."""
    command = [str(java), "-Xmx2g", str(READER), str(recording)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS, check=False)
        if done.returncode != 0:
            return Reading([], f"stack_reader_failed:{done.returncode}")
        return parse(done.stdout.split("\n"))
    except subprocess.TimeoutExpired:
        return Reading([], "stack_reader_timed_out")
    except MemoryError:
        return Reading([], "stack_reader_output_too_large")
    except OSError:
        return Reading([], "stack_reader_os_error")
