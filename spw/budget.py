"""Did a change make the game slower than we allow (BridgeForge ROADMAP-3 110.2): `spw budget`.

One played run gives one file (`spw-measured-run-1`), written by BridgeForge from a run's log or by `spw measured-run` from a capture:

    {"schema_version": "spw-measured-run-1", "run_id": "PERF-1", "scenario": {"id": "nex-corvus-day1", "sha256": "..."},
     "environment": {"game_build": "0.98.5a-RC10", "java": "25", "mods": {"nexerelin": "0.12"}},
     "measures": [{"subject": {"kind": "scenario", "id": "nex-corvus-day1"}, "metric": "frame_ms_p95", "unit": "ms", "value": 14.2, "samples": 5400},
                  {"subject": {"kind": "mod", "id": "nexerelin"}, "metric": "...", "unit": "...", "value": null, "missing": "why there is no number"}]}

The budgets are a person's (`spw-performance-budget-1`): for a mod, a hull or a whole scenario, a highest value (`limit`), a highest growth
over the runs before the change (`growth`, 0.1 is a tenth), or both:

    {"schema_version": "spw-performance-budget-1", "budgets": [
      {"subject": {"kind": "scenario", "id": "nex-corvus-day1"}, "metric": "frame_ms_p95", "unit": "ms", "limit": 16.7, "growth": 0.1}]}

A run is one sample, however many frames it holds: frames of one session are not independent of each other. Each figure comes with
the number of runs, their standard deviation and a 95% confidence interval (Student's t; for growth Welch's, of after minus the allowed
multiple of before). OVER and WITHIN are said only when the whole interval lies on that side; else INCONCLUSIVE, as with fewer than
`MIN_RUNS` runs. A run without the number makes the budget NO_DATA: it is never taken as zero, nor quietly left out.

Runs are compared only when they played the same scenario and nothing in their environments differs but what is declared as the change.
"""
from __future__ import annotations

import json
import math
import statistics
from pathlib import Path
from typing import Any

RUN_SCHEMA = "spw-measured-run-1"
BUDGET_SCHEMA = "spw-performance-budget-1"
RESULT_SCHEMA = "spw-budget-result-1"
OVER, WITHIN, INCONCLUSIVE, NO_DATA = "OVER", "WITHIN", "INCONCLUSIVE", "NO_DATA"
KINDS = ("mod", "hull", "scenario")
MIN_RUNS = 3
CONFIDENCE = 0.95
# Two-sided 95% quantiles of Student's t for 1 to 30 degrees of freedom; between and beyond them the next smaller number is taken, whose interval is wider.
T_95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
        2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)
LIMITATIONS = (
    "Each budget is judged at 95% on its own: of twenty budgets that just hold, one may be called OVER or WITHIN by chance.",
    "A mod's sample share counts only classes that it alone has, so it is the least the mod took.",
    "A hull's or a scenario's figure is that of the whole session it was in, not of the hull's own code.",
)


class BudgetError(ValueError):
    """An input that cannot be used, or runs that must not be compared."""


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _key(row: object, where: str) -> tuple[str, str, str, str]:
    subject = row.get("subject") if isinstance(row, dict) else None
    if not isinstance(row, dict) or not isinstance(subject, dict) or subject.get("kind") not in KINDS:
        raise BudgetError(f"{where}: a subject needs a kind ({', '.join(KINDS)}) and an id")
    parts = (subject["kind"], subject.get("id"), row.get("metric"), row.get("unit"))
    if not all(isinstance(part, str) and part for part in parts):
        raise BudgetError(f"{where}: the subject's id, the metric and the unit must be named")
    return parts  # type: ignore[return-value]


def read_run(path: Path) -> dict[str, Any]:
    """One measured run, with its measures by (kind, id, metric, unit)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise BudgetError(f"{path}: cannot be read: {error}") from None
    scenario = data.get("scenario") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("schema_version") != RUN_SCHEMA:
        raise BudgetError(f"{path}: not a {RUN_SCHEMA} file")
    if not isinstance(data.get("run_id"), str) or not data["run_id"] or not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str) \
            or not isinstance(data.get("environment"), dict) or not isinstance(data.get("measures"), list):
        raise BudgetError(f"{path}: needs a run_id, a scenario with an id, an environment and a list of measures")
    measures: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in data["measures"]:
        key = _key(row, str(path))
        if key in measures:
            raise BudgetError(f"{path}: {' '.join(key)} is there twice")
        value = row.get("value")
        if value is not None and not _number(value):
            raise BudgetError(f"{path}: {' '.join(key)}: {value!r} is no number")
        measures[key] = row
    return {"file": path.name, "run_id": data["run_id"], "scenario": scenario, "environment": data["environment"], "measures": measures}


def read_budgets(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise BudgetError(f"{path}: cannot be read: {error}") from None
    rows = data.get("budgets") if isinstance(data, dict) and data.get("schema_version") == BUDGET_SCHEMA else None
    if not isinstance(rows, list) or not rows:
        raise BudgetError(f"{path}: not a {BUDGET_SCHEMA} file with at least one budget")
    seen = set()
    for row in rows:
        key = _key(row, str(path))
        if key in seen:
            raise BudgetError(f"{path}: {' '.join(key)} has two budgets")
        seen.add(key)
        bounds = {name: row[name] for name in ("limit", "growth") if name in row}
        if not bounds or not all(_number(bound) and bound >= 0 for bound in bounds.values()):
            raise BudgetError(f"{path}: {' '.join(key)} needs a limit or a growth, each a number from 0")
        if unknown := sorted(set(row) - {"subject", "metric", "unit", "limit", "growth", "why"}):
            raise BudgetError(f"{path}: {' '.join(key)}: unknown {', '.join(unknown)}")
    return rows


def _flat(environment: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, value in environment.items():
        found |= _flat(value, f"{prefix}{name}.") if isinstance(value, dict) else {f"{prefix}{name}": value}
    return found


def _declared(name: str, changed: list[str]) -> bool:
    return any(name == one or name.startswith(f"{one}.") for one in changed)


def check_matched(before: list[dict[str, Any]], after: list[dict[str, Any]], changed: list[str]) -> dict[str, Any]:
    """What differs between the two sides, all of it declared. Refuses anything else: a run played twice over, another scenario, a
    side that is not of one piece, or a difference nobody named."""
    runs = [*before, *after]
    names = [run["run_id"] for run in runs]
    if twice := sorted({name for name in names if names.count(name) > 1}):
        raise BudgetError(f"given twice: {', '.join(twice)}")
    if any(not run["scenario"].get("sha256") for run in runs):
        raise BudgetError("a run does not say which version of its scenario it played (scenario.sha256)")
    if len(played := {(run["scenario"]["id"], run["scenario"]["sha256"]) for run in runs}) > 1:
        raise BudgetError(f"not the same scenario: {', '.join(sorted(f'{name} ({digest[:12]})' for name, digest in played))}")
    if silent := sorted(run["run_id"] for run in runs if not any(value is not None for value in _flat(run["environment"]).values())):
        raise BudgetError(f"nothing is recorded of the environment of {', '.join(silent)}, so it cannot be compared")
    for side, group in (("before", before), ("after", after)):
        for run in group[1:]:
            first, other = _flat(group[0]["environment"]), _flat(run["environment"])
            if odd := sorted(name for name in {*first, *other} if first.get(name) != other.get(name)):
                raise BudgetError(f"the runs {side} are not alike: {run['run_id']} differs from {group[0]['run_id']} in {', '.join(odd)}")
    if not before:
        return {}
    old, new = _flat(before[0]["environment"]), _flat(after[0]["environment"])
    differs = {name: {"before": old.get(name), "after": new.get(name)} for name in sorted({*old, *new}) if old.get(name) != new.get(name)}
    if undeclared := [name for name in differs if not _declared(name, changed)]:
        raise BudgetError(f"also different, and not declared as the change: {', '.join(undeclared)}")
    if idle := [name for name in changed if not any(_declared(found, [name]) for found in differs)]:
        raise BudgetError(f"declared as the change, but the same on both sides: {', '.join(idle)}")
    return differs


def _t(freedom: float) -> float:
    return T_95[min(len(T_95), max(1, math.floor(freedom))) - 1]


def spread(values: list[float]) -> dict[str, Any]:
    """Runs, mean, standard deviation and the mean's interval; the last two only from two runs on."""
    mean = statistics.fmean(values)
    if len(values) < 2:
        return {"runs": len(values), "mean": mean, "sd": None, "interval": None}
    sd = statistics.stdev(values)
    half = _t(len(values) - 1) * sd / math.sqrt(len(values))
    return {"runs": len(values), "mean": mean, "sd": sd, "interval": [mean - half, mean + half]}


def excess(before: list[float], after: list[float], growth: float) -> list[float]:
    """The interval of mean(after) - (1 + growth) * mean(before): above zero means it grew by more than allowed."""
    factor = 1 + growth
    parts = (statistics.variance(after) / len(after), factor ** 2 * statistics.variance(before) / len(before))
    error = sum(parts)
    freedom = error ** 2 / (parts[0] ** 2 / (len(after) - 1) + parts[1] ** 2 / (len(before) - 1)) if error else len(after) + len(before) - 2
    middle, half = statistics.fmean(after) - factor * statistics.fmean(before), _t(freedom) * math.sqrt(error)
    return [middle - half, middle + half]


def _side(interval: list[float], bound: float) -> str:
    return OVER if interval[0] > bound else WITHIN if interval[1] <= bound else INCONCLUSIVE


def _values(runs: list[dict[str, Any]], key: tuple[str, str, str, str]) -> tuple[list[float], list[str]]:
    values, missing = [], []
    for run in runs:
        row = run["measures"].get(key)
        if row is None or row.get("value") is None:
            missing.append(f"{run['run_id']}: {(row or {}).get('missing') or 'not measured'}")
        else:
            values.append(float(row["value"]))
    return values, missing


def _worst(verdicts: list[str]) -> str:
    return next(verdict for verdict in (OVER, NO_DATA, INCONCLUSIVE, WITHIN) if verdict in verdicts)


def judge_one(budget: dict[str, Any], before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    key = _key(budget, "budget")
    old, old_missing = _values(before, key)
    new, new_missing = _values(after, key)
    row = {"subject": budget["subject"], "metric": budget["metric"], "unit": budget["unit"], "before": spread(old) if old else None, "after": spread(new) if new else None}
    checks = []
    for name in ("limit", "growth"):
        if name not in budget:
            continue
        missing = new_missing + (old_missing if name == "growth" else [])
        fewest = min(len(new), len(old)) if name == "growth" else len(new)
        check: dict[str, Any] = {"budget": name, "allowed": budget[name]}
        if missing or not new or (name == "growth" and not old):
            check |= {"verdict": NO_DATA, "why": "; ".join(missing) or "no run before the change was given"}
        elif fewest < MIN_RUNS:
            check |= {"verdict": INCONCLUSIVE, "why": f"{fewest} run(s); at least {MIN_RUNS} are needed" + (" on each side" if name == "growth" else "")}
        elif name == "limit":
            check |= {"verdict": _side(row["after"]["interval"], budget[name]), "interval": row["after"]["interval"]}  # type: ignore[index]
        else:
            interval = excess(old, new, budget[name])
            check |= {"verdict": _side(interval, 0.0), "excess_interval": interval}
        checks.append(check)
    return {**row, "checks": checks, "verdict": _worst([check["verdict"] for check in checks])}


def judge(budgets: list[dict[str, Any]], before: list[dict[str, Any]], after: list[dict[str, Any]], changed: list[str]) -> dict[str, Any]:
    if not after:
        raise BudgetError("no run to judge")
    differs = check_matched(before, after, changed)
    rows = [judge_one(budget, before, after) for budget in budgets]
    unknown = sorted({name for run in (*before, *after) for name, value in _flat(run["environment"]).items() if value is None})
    return {"schema_version": RESULT_SCHEMA, "confidence": CONFIDENCE, "scenario": after[0]["scenario"], "changed": differs, "not_recorded": unknown,
            "runs": {"before": [run["run_id"] for run in before], "after": [run["run_id"] for run in after]},
            "verdict": _worst([row["verdict"] for row in rows]), "budgets": rows, "limitations": list(LIMITATIONS)}


def exit_code(result: dict[str, Any]) -> int:
    """0: every budget holds. 1: one is exceeded. 3: none is known to be, but one could not be decided."""
    return {WITHIN: 0, OVER: 1}.get(result["verdict"], 3)


def _figure(side: dict[str, Any] | None, unit: str) -> str:
    if side is None:
        return "no number"
    text = f"{side['mean']:.4g} {unit} ({side['runs']} runs"
    return text + (f", sd {side['sd']:.3g}, 95% {side['interval'][0]:.4g} to {side['interval'][1]:.4g})" if side["interval"] else ")")


def render(result: dict[str, Any]) -> str:
    lines = [f"{result['verdict']}: {result['scenario']['id']}, {len(result['runs']['before'])} run(s) before and {len(result['runs']['after'])} after the change"]
    lines += [f"  changed: {name}: {values['before']} -> {values['after']}" for name, values in result["changed"].items()]
    if result["not_recorded"]:
        lines.append(f"  not recorded, so a difference would not be seen: {', '.join(result['not_recorded'])}")
    for row in result["budgets"]:
        lines.append(f"{row['verdict']:<13}{row['subject']['kind']} {row['subject']['id']}: {row['metric']}")
        if row["before"]:
            lines.append(f"             before {_figure(row['before'], row['unit'])}")
        lines.append(f"             after  {_figure(row['after'], row['unit'])}")
        for check in row["checks"]:
            allowed = f"at most {check['allowed']:g} {row['unit']}" if check["budget"] == "limit" else f"at most {check['allowed']:.0%} more than before"
            beyond = check.get("excess_interval")
            lines.append(f"             {allowed}: {check['verdict']}" + (f" ({check['why']})" if check.get("why") else "")
                         + (f" (beyond the allowed: {beyond[0]:.3g} to {beyond[1]:.3g} {row['unit']})" if beyond else ""))
    return "\n".join([*lines, *(f"note: {text}" for text in result["limitations"])]) + "\n"


def run_of_capture(performance: dict[str, Any], snapshot: dict[str, Any], *, run_id: str, scenario: str, scenario_sha256: str) -> dict[str, Any]:
    """A measured run from a capture's `performance-report.json`: each mod's share of the execution samples that have an owner. A mod
    whose samples could not be told apart keeps its reason instead of a number."""
    from .comparability import _variable_values

    if performance.get("metric") != "attributed_execution_samples" or not isinstance(performance.get("mods"), list):
        raise BudgetError("not a performance-report.json of `spw analyze` or `spw diagnose`")
    total = performance.get("total_attributed_samples")
    measures = []
    for mod in performance["mods"]:
        samples = mod.get("attributed_samples")
        row: dict[str, Any] = {"subject": {"kind": "mod", "id": mod["mod_id"]}, "metric": "attributed_sample_share", "unit": "share", "samples": total}
        if mod.get("attribution_confidence") == "UNKNOWN" or not _number(total) or total <= 0:
            measures.append({**row, "value": None, "missing": mod.get("limitation") or "the recording has no attributed samples"})
        elif not _number(samples):  # not zero: its samples may be those of a class it shares, which the report counts for no one alone
            measures.append({**row, "value": None, "missing": "no sample was attributed to this mod alone"})
        else:
            measures.append({**row, "value": samples / total})
    environment = {name: list(value) if isinstance(value, tuple) else value for name, value in _variable_values(snapshot).items()}
    environment["mods"] = {mod["mod_id"]: mod.get("metadata_sha256") for mod in performance["mods"] if mod.get("enabled") is not False}
    return {"schema_version": RUN_SCHEMA, "run_id": run_id, "scenario": {"id": scenario, "sha256": scenario_sha256}, "environment": environment, "measures": measures}
