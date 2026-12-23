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


def parse(lines: Iterable[str]) -> tuple[list[Sample], str | None]:
    """(samples, why they cannot be trusted or None). Without the END line and its count the output was cut."""
    classes: dict[str, str] = {}
    stacks: dict[str, tuple[bool, tuple[str, ...]]] = {"0": (False, ())}
    threads: dict[str, ThreadIdentity | None] = {"0": None}
    samples: list[Sample] = []
    ended = None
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
                ended = int(cells[0])
    except (IndexError, KeyError, ValueError):
        return [], "stack_reader_output_unparseable"
    return (samples, None) if ended == len(samples) else ([], "stack_reader_output_incomplete")


def read_samples(java: Path, recording: Path) -> tuple[list[Sample], str | None]:
    """Never raises for a bad recording or tool: no samples and a short reason instead, as `read_events_with_status`."""
    command = [str(java), "-Xmx2g", str(READER), str(recording)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS, check=False)
        if done.returncode != 0:
            return [], f"stack_reader_failed:{done.returncode}"
        return parse(done.stdout.splitlines())
    except subprocess.TimeoutExpired:
        return [], "stack_reader_timed_out"
    except MemoryError:
        return [], "stack_reader_output_too_large"
    except OSError:
        return [], "stack_reader_os_error"
