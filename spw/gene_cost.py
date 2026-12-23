"""What a carried gene costs in a recorded session (BridgeForge 94.G6): `spw gene-cost`.

A gene is a few classes of a mod, so the per-mod attribution of `spw analyze` cannot tell it from its host. This reads the same
`jdk.ExecutionSample` events and counts, per thread, the samples with

- *self*: a gene class as the first frame that is not the JDK's, the rule `attribution.py` uses for a mod;
- *inclusive*: a gene class anywhere in the stack, so work it asks the game or a library to do counts too.

Time in native code (OpenGL, sound, compression) is not in those events but in `jdk.NativeMethodSample`, which has a period of its
own and includes waiting; it is counted apart and never added.

Like every SPW figure these are samples, never a CPU percentage. The verdict says whether the cost was measured, not whether it
is acceptable. PASS needs all of: a readable recording, at least `MIN_SAMPLES` on the thread the gene runs on, the gene seen in
it, few stacks cut short, and the gene's classes coming from the one enabled mod that carries it. Else UNKNOWN, with the reasons.
No sample of the gene is UNKNOWN too: the recording cannot tell a cheap gene from one that never ran or was not in the session.
Unless BridgeForge saw it work in that same session (`in_play_problem`): then no sample means too cheap to see, and the cost is
the bound `share_not_seen_below`, under which 95 sessions in 100 would show none.
A gene without classes has no samples of its own and reads NOT_RUN.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from .attribution import _first_application_class
from .gene_manifest import evidence_problems
from .jfr_events import resolve_thread_labels
from .stack_samples import JAVA_SAMPLE, NATIVE_SAMPLE, Sample

EVIDENCE_KIND = "gene-cost"
MIN_SAMPLES = 1000  # on the gene's busiest thread; below this a share under 0.3% cannot be seen at all
MAX_CUT_SHARE = 0.01  # of all samples: stacks the recording cut short (64 frames by default), whose callers may be the gene

LIMITATIONS = (
    "Samples, not time: a share is of the execution samples taken. The whole recording counts, start-up included.",
    "Time in native code is counted apart, in `native`, and is in no share.",
    "What the gene causes elsewhere is not counted: ships it spawns, markets it adds, listeners of other mods it wakes, and the "
    "genes it needs.",
    "Genes of one mod can share classes, so their costs must not be added up.",
    "The mod-ownership file lists jar classes only: a loose script of the same name in another mod is not seen, nor is a second "
    "top-level class in a loose script of the gene.",
)


def _is_gene_class(name: str, classes: frozenset[str]) -> bool:
    return name in classes or any(name.startswith(f"{owner}$") for owner in classes)  # nested and anonymous classes


def in_play_problem(evidence: object, gene: dict[str, Any], session: str) -> str | None:
    """Why this is not BridgeForge's evidence (`gene boot evaluate`) that the gene worked in the session `session`, or None. The
    session is tied by its test id, which the recording's file name must be."""
    problems = evidence_problems(evidence)
    if problems or not isinstance(evidence, dict):
        return "; ".join(problems)
    if evidence["gene"]["identity"] != gene["identity"]:
        return "it is about another gene"
    if evidence.get("test_id") != session:
        return f"it is about the run {evidence.get('test_id')}, not {session}, the recording's name"
    expression = evidence.get("expression")
    if evidence["verdict"] != "PASS" or not isinstance(expression, dict) or expression.get("verdict") != "OBSERVED":
        return "the gene was not seen working in that run"
    return None


def ownership_problem(ownership: object) -> str | None:
    """Why this is not a mod-ownership.json of `spw inventory`, or None."""
    if not isinstance(ownership, dict):
        return "it is not a JSON object"
    index, mods = ownership.get("class_index"), ownership.get("mods")
    if not isinstance(index, dict) or not all(isinstance(v, list) and all(isinstance(o, str) for o in v) for v in index.values()):
        return "class_index is not an object of owner lists"
    if not isinstance(mods, list) or not all(isinstance(mod, dict) and isinstance(mod.get("local_id"), str) for mod in mods):
        return "mods is not a list of mods"
    return None


def _owner_reasons(classes: dict[str, bool], mod_id: str, ownership: dict[str, Any]) -> tuple[dict[str, list[str]], list[str]]:
    """({gene class: its owners in the session}, why the samples may not be this gene's). All enabled mods share one class loader
    and a jar class beats a loose script of that name, whichever mod has it (BridgeForge RC8-14, RC8-68)."""
    found = Counter(mod["local_id"] for mod in ownership["mods"] if mod.get("enabled") is not False)
    installed = {mod["local_id"] for mod in ownership["mods"]}
    reasons = []
    if not found[mod_id]:
        reasons.append(f"{mod_id} is not an enabled mod of the session")
    elif found[mod_id] > 1:
        reasons.append(f"{found[mod_id]} mod folders have the id {mod_id}")
    unread = [f.get("file") for f in ownership.get("findings") or [] if isinstance(f, dict) and f.get("id") == "unreadable-jar"]
    if unread:
        reasons.append(f"jars that could not be read may have the class too: {', '.join(map(str, unread))}")
    owners = {}
    for name, from_jar in classes.items():
        # an owner that is no installed mod is the game itself or Fast Rendering, always in the session
        having = sorted({o for o in ownership["class_index"].get(name.replace(".", "/")) or [] if found[o] or o not in installed})
        owners[name] = having
        others = [owner for owner in having if owner != mod_id]
        if others:
            reasons.append(f"{name} is also in {', '.join(others)}")
        elif from_jar and not having:
            reasons.append(f"{name} is in no jar of an enabled mod")
    return owners, reasons


def _count(samples: list[Sample], wanted: frozenset[str]) -> dict[str, Any]:
    labels = resolve_thread_labels(sample.thread for sample in samples if sample.thread is not None)
    threads: dict[str, Counter[str]] = {}
    by_class: Counter[str] = Counter()
    without_stack = 0
    for sample in samples:
        names = sample.classes
        if not names:
            without_stack += 1
            continue
        thread = threads.setdefault(labels[sample.thread] if sample.thread is not None else "UNKNOWN", Counter())
        thread["samples"] += 1
        if _is_gene_class(_first_application_class(list(names)) or "", wanted):
            thread["self"] += 1
        found = next((name for name in names if _is_gene_class(name, wanted)), None)
        if found is not None:
            thread["inclusive"] += 1
            by_class[found] += 1
        elif sample.cut:
            thread["cut"] += 1  # the callers of the frames it has are not in the recording
    ordered = sorted(threads.items(), key=lambda item: (-item[1]["inclusive"], -item[1]["samples"], item[0]))
    rows = {name: {"samples": c["samples"], "self": c["self"], "inclusive": c["inclusive"], "cut_short": c["cut"],
                   "share_inclusive": _share(c["inclusive"], c["samples"]),
                   "share_inclusive_at_most": _share(c["inclusive"] + c["cut"], c["samples"])} for name, c in ordered}
    totals = {key: sum(row[key] for row in rows.values()) for key in ("samples", "self", "inclusive", "cut_short")}
    return {**totals, "without_stack": without_stack, "by_class": dict(by_class.most_common()), "threads": rows}


def _share(count: int, total: int) -> float | None:
    return round(count / total, 6) if total else None


def _sample_reasons(java: dict[str, Any], native: dict[str, Any], seen_working: bool) -> list[str]:
    reasons = []
    if not java["inclusive"] and (native["inclusive"] or not seen_working):
        elsewhere = f", though {native['inclusive']} native samples do" if native["inclusive"] else ""
        reasons.append(f"none of {java['samples']} execution samples shows the gene{elsewhere}: it may be cheap, idle or not in the session")
    busiest = next(iter(java["threads"].values()), {"samples": 0})  # without a gene sample, the session's busiest thread
    if busiest["samples"] < MIN_SAMPLES:
        reasons.append(f"{busiest['samples']} execution samples on its thread, under {MIN_SAMPLES}")
    if java["cut_short"] > MAX_CUT_SHARE * java["samples"]:
        reasons.append(f"{java['cut_short']} of {java['samples']} stacks were cut short and may be the gene's; record with a larger stackdepth")
    return reasons


def measure(samples: list[Sample], read_failure: str | None, classes: dict[str, bool], mod_id: str,
            ownership: dict[str, Any], *, seen_working: bool = False) -> dict[str, Any]:
    """The cost of the gene that `mod_id` carries as `classes` ({dotted name: is it in a jar}), from the recording's samples.
    `seen_working`: BridgeForge saw the gene work in this session."""
    result: dict[str, Any] = {"mod_id": mod_id, "classes": sorted(classes), "metric": "execution_samples", "seen_working": seen_working, "limitations": list(LIMITATIONS)}
    if not classes:
        return {**result, "verdict": "NOT_RUN", "reasons": ["the gene carries no class, so it has no execution samples of its own"]}
    owners, reasons = _owner_reasons(classes, mod_id, ownership)
    result["owners"] = owners
    if read_failure is not None:
        return {**result, "verdict": "UNKNOWN", "java": None, "native": None,
                "reasons": [f"reading the samples failed: {read_failure}", *reasons]}
    wanted = frozenset(classes)
    java = _count([sample for sample in samples if sample.kind == JAVA_SAMPLE], wanted)
    native = _count([sample for sample in samples if sample.kind == NATIVE_SAMPLE], wanted)
    reasons += _sample_reasons(java, native, seen_working)
    bound = _share(3 + java["cut_short"], java["samples"]) if not java["inclusive"] else None
    return {**result, "share_not_seen_below": bound, "verdict": "UNKNOWN" if reasons else "PASS", "reasons": reasons, "java": java, "native": native}
