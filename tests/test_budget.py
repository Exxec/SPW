"""Budgets for played runs (BridgeForge ROADMAP-3 110.2): an overrun is said, noise is not called one, and what is missing is never zero."""
import contextlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from spw import budget as b
from spw.cli import main

SCENE = {"id": "day1", "sha256": "a" * 64}
FRAME = {"subject": {"kind": "scenario", "id": "day1"}, "metric": "frame_ms_p95", "unit": "ms"}
HULL = {"subject": {"kind": "hull", "id": "eagle"}, "metric": "frame_ms_p95", "unit": "ms"}
MOD = {"subject": {"kind": "mod", "id": "m"}, "metric": "attributed_sample_share", "unit": "share"}
KEY = ("scenario", "day1", "frame_ms_p95", "ms")


def run(name, value, version="1", scenario=SCENE, **more):
    row = {**FRAME, "value": value} if value is not None else {**FRAME, "value": None, "missing": "the log has no frame line"}
    return {"schema_version": b.RUN_SCHEMA, "run_id": name, "scenario": scenario, "environment": {"game_build": "RC10", "mods": {"m": version}}, "measures": [row], **more}


def runs(side, values, version="1"):
    return [run(f"{side}{number}", value, version) for number, value in enumerate(values)]


def read(raw):
    """As `read_run` gives it."""
    return {**raw, "file": "x", "measures": {b._key(row, "x"): row for row in raw["measures"]}}


def judged(budget, before, after, changed=("mods.m",)):
    return b.judge([budget], [read(one) for one in before], [read(one) for one in after], list(changed) if before else [])


class VerdictTests(unittest.TestCase):
    def verdict(self, budget, before, after):
        result = judged({**FRAME, **budget}, runs("a", before), runs("b", after, "2"))
        return result["verdict"], result["budgets"][0]["checks"][0]

    def test_a_real_overrun(self):
        self.assertEqual(self.verdict({"limit": 16.7}, [], [20.1, 20.4, 19.8, 20.2])[0], b.OVER)
        self.assertEqual(self.verdict({"growth": 0.1}, [14.0, 14.2, 13.9, 14.1], [17.0, 17.3, 16.9, 17.1])[0], b.OVER)

    def test_within(self):
        self.assertEqual(self.verdict({"limit": 16.7}, [], [12.0, 12.2, 11.9])[0], b.WITHIN)
        self.assertEqual(self.verdict({"growth": 0.1}, [14.0, 14.2, 13.9, 14.1], [14.1, 14.0, 14.2, 13.9])[0], b.WITHIN)
        self.assertEqual(self.verdict({"growth": 0.5}, [0, 0, 0], [0, 0, 0])[0], b.WITHIN)

    def test_noise_is_inconclusive_even_when_the_mean_is_over(self):
        verdict, check = self.verdict({"limit": 16.7}, [], [12.0, 26.0, 15.0, 19.0])
        self.assertEqual(verdict, b.INCONCLUSIVE)
        self.assertLess(check["interval"][0], 16.7)
        self.assertGreater(check["interval"][1], 16.7)
        self.assertEqual(self.verdict({"growth": 0.1}, [14.0, 9.0, 22.0], [17.0, 11.0, 26.0])[0], b.INCONCLUSIVE)

    def test_a_growth_inside_the_allowance_is_no_overrun(self):
        self.assertEqual(self.verdict({"growth": 0.3}, [10.0, 10.1, 9.9], [12.0, 12.1, 11.9])[0], b.WITHIN)
        self.assertEqual(self.verdict({"growth": 0.1}, [10.0, 10.1, 9.9], [12.0, 12.1, 11.9])[0], b.OVER)

    def test_too_few_runs(self):
        verdict, check = self.verdict({"limit": 16.7}, [], [99.0, 99.0])
        self.assertEqual((verdict, check["why"]), (b.INCONCLUSIVE, "2 run(s); at least 3 are needed"))
        self.assertIn("1 run(s); at least 3 are needed on each side", self.verdict({"growth": 0.1}, [1.0], [2.0, 2.0, 2.0])[1]["why"])

    def test_a_missing_number_is_no_zero_and_is_not_left_out(self):
        verdict, check = self.verdict({"limit": 16.7}, [], [12.0, 12.1, 12.2, None])
        self.assertEqual((verdict, check["why"]), (b.NO_DATA, "b3: the log has no frame line"))
        self.assertEqual(self.verdict({"growth": 0.1}, [None, 1.0, 1.0, 1.0], [1.0, 1.0, 1.0])[0], b.NO_DATA)
        self.assertEqual(self.verdict({"growth": 0.1}, [], [1.0, 1.0, 1.0])[1]["why"], "no run before the change was given")
        other = judged({**HULL, "limit": 1}, [], runs("b", [1, 1, 1]))["budgets"][0]
        self.assertEqual((other["verdict"], other["after"]), (b.NO_DATA, None))
        self.assertIn("b0: not measured", other["checks"][0]["why"])

    def test_the_worst_of_a_budgets_two_bounds_counts(self):
        result = judged({**FRAME, "limit": 100, "growth": 0.1}, runs("a", [10.0, 10.1, 9.9]), runs("b", [12.0, 12.1, 11.9], "2"))
        self.assertEqual([check["verdict"] for check in result["budgets"][0]["checks"]], [b.WITHIN, b.OVER])
        self.assertEqual((result["verdict"], b.exit_code(result)), (b.OVER, 1))

    def test_the_figures_against_a_worked_example(self):
        side = b.spread([10.0, 12.0, 14.0])  # sd 2, standard error 1.1547, t(2) 4.303
        self.assertEqual((side["runs"], side["mean"], side["sd"]), (3, 12.0, 2.0))
        self.assertAlmostEqual(side["interval"][0], 12 - 4.968676, 5)
        self.assertIsNone(b.spread([1.0])["interval"])
        low, high = b.excess([10.0, 12.0, 14.0], [20.0, 22.0, 24.0], 0.0)  # both variances 4: Welch has 4 degrees of freedom, t 2.776
        self.assertAlmostEqual((low + high) / 2, 10.0)
        self.assertAlmostEqual(high - low, 2 * 2.776 * (8 / 3) ** 0.5, 5)
        self.assertEqual((b._t(2.9), b._t(0.4), b._t(400)), (4.303, 12.706, 2.042))

    def test_equal_runs_are_seldom_called_over_and_a_clear_growth_nearly_always(self):
        dice = random.Random(1102)
        alarms = seen = 0
        for _ in range(400):
            before, same, worse = ([dice.gauss(mean, 1.0) for _ in range(6)] for mean in (15.0, 15.0, 20.0))
            alarms += b.excess(before, same, 0.0)[0] > 0
            seen += b.excess(before, worse, 0.1)[0] > 0
        self.assertLess(alarms, 400 * 0.05)
        self.assertGreater(seen, 400 * 0.95)


class MatchedTests(unittest.TestCase):
    def refused(self, before, after, words, changed=("mods.m",)):
        with self.assertRaisesRegex(b.BudgetError, words):
            b.check_matched([read(one) for one in before], [read(one) for one in after], list(changed))

    def test_only_the_declared_change_may_differ(self):
        before, after = runs("a", [1, 1]), runs("b", [1, 1], "2")
        differs = b.check_matched([read(one) for one in before], [read(one) for one in after], ["mods"])
        self.assertEqual(differs, {"mods.m": {"before": "1", "after": "2"}})
        self.refused(before, after, "not declared as the change: mods.m", ())
        self.refused(before, after, "not declared as the change: mods.m", ("mods.mm",))
        self.refused(before, after, "same on both sides: game_build", ("mods.m", "game_build"))
        self.refused(before, [run("b", 1, "2", environment={"game_build": "RC10", "mods": {"m": "2", "extra": "1"}})], "mods.extra")

    def test_runs_that_do_not_belong_together(self):
        self.refused([], [run("x", 1), run("x", 1)], "given twice: x")
        self.refused([run("x", 1)], [run("x", 1, "2")], "given twice: x")
        self.refused([], [run("x", 1), run("y", 1, scenario={"id": "day1", "sha256": "b" * 64})], "not the same scenario")
        self.refused([], [run("x", 1, scenario={"id": "day1"})], "which version of its scenario")
        self.refused([], [run("x", 1), run("y", 1, "2")], "after are not alike: y differs from x in mods.m")
        self.refused([], [run("x", 1, environment={"java": None})], "nothing is recorded of the environment of x")

    def test_what_an_environment_leaves_open_is_said(self):
        after = [run(name, 1.0, environment={"game_build": "RC10", "java": None}) for name in "xyz"]
        self.assertIn("a difference would not be seen: java", b.render(judged({**FRAME, "limit": 2}, [], after)))


class CaptureTests(unittest.TestCase):
    REPORT = {"metric": "attributed_execution_samples", "total_attributed_samples": 200, "mods": [
        {"mod_id": "m", "attributed_samples": 50, "attribution_confidence": "MIXED_STATIC_OWNER", "metadata_sha256": "c", "enabled": True},
        {"mod_id": "idle", "attributed_samples": None, "attribution_confidence": "MIXED_STATIC_OWNER", "metadata_sha256": "d", "enabled": True},
        {"mod_id": "twin", "attributed_samples": None, "attribution_confidence": "UNKNOWN", "limitation": "ambiguous mod id", "metadata_sha256": None, "enabled": False}]}

    def test_shares_with_their_reasons(self):
        made = b.run_of_capture(self.REPORT, {"capture_level": "STANDARD"}, run_id="r", scenario="s", scenario_sha256="e")
        self.assertEqual([(row["subject"]["id"], row["value"], row.get("missing")) for row in made["measures"]], [("m", 0.25, None), ("idle", None, "no sample was attributed to this mod alone"), ("twin", None, "ambiguous mod id")])
        self.assertEqual((made["environment"]["mods"], made["environment"]["capture_settings"]), ({"m": "c", "idle": "d"}, "STANDARD"))
        failed = b.run_of_capture({**self.REPORT, "total_attributed_samples": None}, {}, run_id="r", scenario="s", scenario_sha256="e")
        self.assertEqual([row["value"] for row in failed["measures"]], [None, None, None])
        with self.assertRaises(b.BudgetError):
            b.run_of_capture({}, {}, run_id="r", scenario="s", scenario_sha256="e")


class CommandTests(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.root = Path(held.name)

    def put(self, name, data):
        path = self.root / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return str(path)

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as said:
            return main(list(args)), out.getvalue(), said.getvalue()

    def test_from_files_to_a_verdict(self):
        budget = self.put("budget.json", {"schema_version": b.BUDGET_SCHEMA, "budgets": [{**FRAME, "limit": 16.7, "growth": 0.1, "why": "60 frames a second"}]})
        before = [self.put(f"{one['run_id']}.json", one) for one in runs("a", [14.0, 14.2, 13.9])]
        slow = [self.put(f"{one['run_id']}.json", one) for one in runs("b", [20.0, 20.2, 19.9], "2")]
        code, out, said = self.call("budget", budget, "--before", *before, "--after", *slow, "--changed", "mods.m", "--output", str(self.root / "out" / "result.json"))
        self.assertEqual(code, 1, said)
        for words in ("OVER: day1, 3 run(s) before and 3 after", "mods.m: 1 -> 2", "before 14.03 ms (3 runs, sd 0.153, 95% 13.65 to 14.41)", "at most 16.7 ms: OVER", "at most 10% more than before: OVER"):
            self.assertIn(words, out)
        self.assertEqual(json.loads((self.root / "out" / "result.json").read_text(encoding="utf-8"))["verdict"], b.OVER)
        self.assertEqual(json.loads(self.call("budget", budget, "--before", *before[:2], "--after", *slow, "--changed", "mods.m", "--json")[1])["verdict"], b.OVER)
        self.assertEqual(self.call("budget", budget, "--after", *before)[0], 3)  # nothing to measure the growth from
        code, _out, said = self.call("budget", budget, "--before", *before, "--after", *slow)
        self.assertEqual(code, 2)
        self.assertIn("not declared as the change: mods.m", said)

    def test_a_run_as_bridgeforge_writes_it(self):
        made = b.read_run(Path(__file__).parent / "fixtures" / "measured-run" / "bridgeforge.json")
        self.assertEqual(made["measures"]["scenario", "eagle-duel", "campaign_frame_ms_mean", "ms"]["missing"], "the log has no campaign frame line")
        self.assertEqual(made["measures"]["hull", "eagle", "duel_frame_ms_mean", "ms"]["value"], 18.5)
        with self.assertRaisesRegex(b.BudgetError, "given twice: PERF-1"):
            b.check_matched([], [made, made], [])

    def test_files_that_cannot_be_used(self):
        for data, words in (("{", "cannot be read"), ([], "not a spw-measured-run-1"), ({**run("x", 1), "run_id": ""}, "needs a run_id"), ({**run("x", 1), "measures": [{**FRAME, "value": "9"}]}, "is no number"),
                            ({**run("x", 1), "measures": [{**FRAME, "value": 1}] * 2}, "is there twice"), ({**run("x", 1), "measures": [{"metric": "m"}]}, "a subject needs a kind"),
                            ({**run("x", 1), "measures": [{**FRAME, "unit": ""}]}, "must be named")):
            with self.subTest(words), self.assertRaisesRegex(b.BudgetError, words):
                b.read_run(Path(self.put("run.json", data)))
        for rows, words in (([], "at least one budget"), ([FRAME], "needs a limit or a growth"), ([{**FRAME, "limit": -1}], "needs a limit or a growth"), ([{**FRAME, "limit": 1}, {**FRAME, "growth": 1}], "has two budgets"),
                            ([{**FRAME, "limit": 1, "grwth": 1}], "unknown grwth"), ("no", "at least one budget")):
            with self.subTest(words), self.assertRaisesRegex(b.BudgetError, words):
                b.read_budgets(Path(self.put("budget.json", {"schema_version": b.BUDGET_SCHEMA, "budgets": rows})))
        with self.assertRaisesRegex(b.BudgetError, "cannot be read"):
            b.read_budgets(Path(self.put("budget.json", "{")))

    def test_a_captures_run_can_be_judged(self):
        artifacts, scenario = self.root / "artifacts", self.put("day1.json", "{}")
        self.assertEqual(self.call("measured-run", str(artifacts), "--run-id", "r", "--scenario", scenario, "--output", str(self.root / "r.json"))[0], 2)
        artifacts.mkdir()
        self.put("artifacts/performance-report.json", CaptureTests.REPORT)
        made = []
        for name in ("r1", "r2", "r3"):
            made.append(str(self.root / f"{name}.json"))
            self.assertEqual(self.call("measured-run", str(artifacts), "--run-id", name, "--scenario", scenario, "--output", made[-1])[0], 0)
        budget = self.put("budget.json", {"schema_version": b.BUDGET_SCHEMA, "budgets": [{**MOD, "limit": 0.2}]})
        code, out, said = self.call("budget", budget, "--after", *made)
        self.assertEqual(code, 1, said + out)
        self.put("artifacts/performance-report.json", "{}")
        self.assertEqual(self.call("measured-run", str(artifacts), "--run-id", "r", "--scenario", scenario, "--output", made[0])[0], 2)


if __name__ == "__main__":
    unittest.main()
