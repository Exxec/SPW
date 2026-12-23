"""What a carried gene costs in a recorded session (BridgeForge 94.G6): `spw gene-cost`.

A gene is a few classes of a mod, so the per-mod attribution of `spw analyze` cannot tell it from its host. This reads the same
`jdk.ExecutionSample` events and counts, per thread, the samples with

- *self*: a gene class as the first frame that is not the JDK's, the rule `attribution.py` uses for a mod;
- *inclusive*: a gene class anywhere in the stack, so work it asks the game or a library to do counts too.

Like every SPW figure these are samples, never a CPU percentage. A cost with no gene sample is not zero: with N samples in all,
a share up to about 3/N would show none 95 times in 100 (`share_not_seen_below`).

The verdict says whether the cost was measured, not whether it is acceptable: PASS, measured; UNKNOWN, the recording cannot
tell (a failed read, too few samples, or a gene class that more than one enabled mod has). A gene without classes costs nothing
of its own here and reads NOT_RUN.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from .attribution import _first_application_class
from .jfr_events import event_thread_identity, resolve_thread_labels, stack_class_names

EVIDENCE_KIND = "gene-cost"
MIN_SAMPLES = 1000  # below this a share under 0.3% cannot be seen at all
STACK_DEPTH = 1024  # `jfr print` gives 5 frames unless asked: a gene class called through more was missed (JDK 25, 2026-12-23)

LIMITATIONS = (
    "Samples, not time: a share is of the execution samples taken, per thread or in all.",
    "What the gene causes elsewhere is not counted: ships it spawns, markets it adds, listeners of other mods it wakes.",
    "The session decides the figure: a gene that did nothing in it has no samples.",
)


def _is_gene_class(name: str, classes: frozenset[str]) -> bool:
    return name in classes or name.split("$", 1)[0] in classes  # nested and anonymous classes


def _is_truncated(event: dict[str, Any]) -> bool:
    stack = event.get("stackTrace")
    return isinstance(stack, dict) and bool(stack.get("truncated"))


def ambiguous_classes(classes: list[str], ownership: dict[str, Any] | None) -> dict[str, list[str]]:
    """{gene class: the mods whose jars have it}, for classes that more than one has. The game loads only one of them."""
    index = (ownership or {}).get("class_index") or {}
    owners = {name: index.get(name.replace(".", "/")) or [] for name in classes}
    return {name: sorted(found) for name, found in owners.items() if len(found) > 1}


def _share(count: int, total: int) -> float | None:
    return round(count / total, 6) if total else None


def measure(events: list[dict[str, Any]], read_failure: str | None, classes: list[str],
            ownership: dict[str, Any] | None = None) -> dict[str, Any]:
    """The cost of the gene that carries `classes`, from the recording's execution samples."""
    wanted = frozenset(classes)
    identities = [event_thread_identity(event) for event in events]
    labels = resolve_thread_labels(identity for identity in identities if identity is not None)
    totals: Counter[str] = Counter()
    own: Counter[str] = Counter()
    inclusive: Counter[str] = Counter()
    by_class: Counter[str] = Counter()
    truncated = 0
    for event, identity in zip(events, identities):
        names = stack_class_names(event)
        if not names:
            continue
        thread = labels[identity] if identity is not None else "UNKNOWN"
        totals[thread] += 1
        if _is_gene_class(_first_application_class(names) or "", wanted):
            own[thread] += 1
        found = next((name for name in names if _is_gene_class(name, wanted)), None)
        if found is not None:
            inclusive[thread] += 1
            by_class[found] += 1
        elif _is_truncated(event):
            truncated += 1  # the rest of its stack is not in the recording
    total = sum(totals.values())
    ambiguous = ambiguous_classes(classes, ownership)
    reasons = []
    if read_failure is not None:
        reasons.append(f"reading the execution samples failed: {read_failure}")
    elif total < MIN_SAMPLES:
        reasons.append(f"{total} execution samples with a stack, under {MIN_SAMPLES}")
    if ambiguous:
        reasons.append("a gene class is in more than one mod: " + ", ".join(f"{k} ({', '.join(v)})" for k, v in ambiguous.items()))
    if not classes:
        verdict, reasons = "NOT_RUN", ["the gene carries no class, so it has no execution samples of its own"]
    else:
        verdict = "UNKNOWN" if reasons else "PASS"
    failed = read_failure is not None
    seen = sum(inclusive.values())
    return {
        "verdict": verdict,
        "reasons": reasons,
        "classes": classes,
        "ownership_checked": ownership is not None,
        "metric": "execution_samples",
        "samples_total": None if failed else total,
        "samples_self": None if failed else sum(own.values()),
        "samples_inclusive": None if failed else seen,
        "share_self": None if failed else _share(sum(own.values()), total),
        "share_inclusive": None if failed else _share(seen, total),
        "share_not_seen_below": _share(3, total) if not failed and not seen else None,
        "samples_truncated_without_gene": None if failed else truncated,
        "by_class": dict(by_class.most_common()),
        "threads": {thread: {"samples": totals[thread], "self": own[thread], "inclusive": inclusive[thread],
                             "share_inclusive": _share(inclusive[thread], totals[thread])}
                    for thread, _count in inclusive.most_common()},
        "limitations": list(LIMITATIONS),
    }
