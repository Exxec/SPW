import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import spw
from spw import cli
from spw.gene_cost import MIN_SAMPLES, measure, ownership_problem
from spw.gene_manifest import evidence_problems, gene_classes, identity

ROOT = Path(__file__).resolve().parent.parent
GENE = "data.scripts.FxSpawner"


CLASSES = {GENE: True}


def sample(*classes: str, thread: str = "main", cut: bool = False, native: bool = False) -> dict:
    frames = [{"method": {"type": {"name": name}, "name": "run"}} for name in classes]
    return {"type": "jdk.NativeMethodSample" if native else "jdk.ExecutionSample", "sampledThread": {"javaName": thread},
            "stackTrace": {"truncated": cut, "frames": frames}}


def session(*special: dict) -> list[dict]:
    return [*special, *[sample("com.fs.Engine")] * MIN_SAMPLES]


def ownership(*owners: str, mods: tuple = (("host", True),), findings: tuple = ()) -> dict:
    return {"class_index": {"data/scripts/FxSpawner": list(owners)} if owners else {}, "findings": list(findings),
            "mods": [{"local_id": mod, "enabled": enabled} for mod, enabled in mods]}


def cost_of(events: list[dict], owned: dict | None = None, classes: dict[str, bool] | None = None, failure: str | None = None) -> dict:
    return measure(events, failure, CLASSES if classes is None else classes, "host", ownership("host") if owned is None else owned)


def manifest(members: list[dict]) -> dict:
    gene = json.loads((ROOT / "tests/fixtures/gene-contract/fixtures/valid-combat-plugin.json").read_text(encoding="utf-8"))
    return {**gene, "members": members, "identity": identity(gene["kind"], members)}


CLASS_MEMBER = {"what": "jar-class", "path": "jars/fx.jar!data/scripts/FxSpawner.class", "sha256": "a" * 64}


class MeasureTests(unittest.TestCase):
    def test_own_code_and_work_it_asks_for_are_counted_apart(self) -> None:
        cost = cost_of(session(sample("java.util.HashMap", GENE, "com.fs.Engine"), sample("com.fs.Engine", GENE), sample("org.host.Plugin")))
        self.assertEqual((cost["verdict"], cost["reasons"]), ("PASS", []))
        self.assertEqual((cost["java"]["self"], cost["java"]["inclusive"], cost["java"]["samples"]), (1, 2, MIN_SAMPLES + 3))

    def test_a_nested_class_is_the_genes_and_a_longer_name_is_not(self) -> None:
        cost = cost_of(session(sample(f"{GENE}$1"), sample(f"{GENE}Two")))
        self.assertEqual(cost["java"]["by_class"], {f"{GENE}$1": 1})
        self.assertEqual(measure([sample("a.B$C$1"), sample("a.B$D")], None, {"a.B$C": True}, "host", ownership())["java"]["inclusive"], 1)

    def test_a_sample_counts_once_however_often_the_gene_is_in_it(self) -> None:
        self.assertEqual(cost_of(session(sample(GENE, "com.fs.Engine", GENE)))["java"]["inclusive"], 1)

    def test_no_gene_sample_is_unknown_not_a_zero_cost(self) -> None:
        cost = cost_of(session())
        self.assertEqual(cost["verdict"], "UNKNOWN")
        self.assertIn("cheap, idle or not in the session", cost["reasons"][0])

    def test_stacks_cut_short_give_a_range_and_many_give_unknown(self) -> None:
        few = cost_of(session(sample(GENE), sample("com.fs.Engine", cut=True), sample(GENE, cut=True)))
        row = few["java"]["threads"]["main"]
        self.assertEqual((few["verdict"], row["cut_short"], row["inclusive"]), ("PASS", 1, 2))  # a cut stack that shows the gene counts
        self.assertEqual((row["share_inclusive"], row["share_inclusive_at_most"]), (0.001994, 0.002991))
        many = cost_of(session(sample(GENE), *[sample("com.fs.Engine", cut=True)] * 20))
        self.assertEqual(many["verdict"], "UNKNOWN")
        self.assertIn("cut short", many["reasons"][0])

    def test_native_time_is_counted_apart_and_named_when_only_it_shows_the_gene(self) -> None:
        cost = cost_of(session(sample("org.lwjgl.GL11", GENE, native=True)))
        self.assertEqual((cost["verdict"], cost["java"]["inclusive"], cost["native"]["inclusive"]), ("UNKNOWN", 0, 1))
        self.assertIn("1 native samples do", cost["reasons"][0])

    def test_every_thread_is_listed_and_the_genes_own_needs_the_samples(self) -> None:
        cost = cost_of(session(*[sample(GENE, thread="render")] * 5))
        self.assertEqual((cost["java"]["threads"]["render"]["share_inclusive"], cost["java"]["threads"]["main"]["samples"]), (1.0, MIN_SAMPLES))
        self.assertEqual(cost["reasons"], [f"5 execution samples on its thread, under {MIN_SAMPLES}"])

    def test_a_failed_read_is_unknown_with_no_figures(self) -> None:
        cost = cost_of([], failure="jfr_print_timed_out")
        self.assertEqual((cost["verdict"], cost["java"], cost["native"]), ("UNKNOWN", None, None))

    def test_a_gene_without_classes_is_not_run(self) -> None:
        self.assertEqual(cost_of(session(), classes={})["verdict"], "NOT_RUN")

    def test_samples_without_a_stack_are_counted(self) -> None:
        self.assertEqual(cost_of(session(sample(GENE), sample()))["java"]["without_stack"], 1)


class OwnerTests(unittest.TestCase):
    """Whose samples they are: every enabled mod shares one class loader, and a jar class beats a loose script of that name."""

    def _reasons(self, owned: dict, from_jar: bool = True) -> list[str]:
        cost = cost_of(session(sample(GENE)), owned, {GENE: from_jar})
        self.assertEqual(cost["verdict"], "UNKNOWN" if cost["reasons"] else "PASS")
        return cost["reasons"]

    def test_the_mod_that_carries_it_alone_is_a_pass(self) -> None:
        self.assertEqual(self._reasons(ownership("host")), [])
        self.assertEqual(self._reasons(ownership(), from_jar=False), [])  # loose scripts are not in the index

    def test_another_enabled_mod_with_the_class_is_unknown(self) -> None:
        both = (("host", True), ("donor", True))
        self.assertEqual(self._reasons(ownership("host", "donor", mods=both)), [f"{GENE} is also in donor"])
        self.assertEqual(self._reasons(ownership("donor", mods=both), from_jar=False), [f"{GENE} is also in donor"])
        self.assertEqual(self._reasons(ownership("host", "__starsector_core__")), [f"{GENE} is also in __starsector_core__"])
        self.assertEqual(self._reasons(ownership("host", "donor", mods=(("host", True), ("donor", None)))), [f"{GENE} is also in donor"])

    def test_a_disabled_donor_does_not_count(self) -> None:
        self.assertEqual(self._reasons(ownership("host", "donor", mods=(("host", True), ("donor", False)))), [])

    def test_a_carrier_that_is_not_in_the_session_is_unknown(self) -> None:
        self.assertEqual(self._reasons(ownership()), [f"{GENE} is in no jar of an enabled mod"])
        self.assertIn("host is not an enabled mod of the session", self._reasons(ownership("host", mods=(("host", False),))))
        self.assertEqual(self._reasons(ownership("host", mods=(("host", True), ("host", True)))), ["2 mod folders have the id host"])

    def test_a_jar_that_could_not_be_read_is_unknown(self) -> None:
        self.assertIn("mods/x/x.jar", self._reasons(ownership("host", findings=({"id": "unreadable-jar", "file": "mods/x/x.jar"},)))[0])

    def test_another_json_file_is_no_ownership_file(self) -> None:
        for wrong in ([], {"findings": []}, {"class_index": ["x"], "mods": []}, {"class_index": {"a": "host"}, "mods": []},
                      {"class_index": {}, "mods": [{}]}):
            with self.subTest(wrong=wrong):
                self.assertIsNotNone(ownership_problem(wrong))
        self.assertIsNone(ownership_problem(ownership("host")))


class ManifestTests(unittest.TestCase):
    def test_jar_classes_and_loose_scripts_are_the_genes_classes(self) -> None:
        members = [CLASS_MEMBER, {"what": "file", "path": "data/hullmods/fx_tanks.java"}, {"what": "file", "path": "graphics/x.png"},
                   {"what": "csv-row", "path": "data/hullmods/hull_mods.csv [fx.java]"}]
        self.assertEqual(gene_classes({"members": members}), {"data.hullmods.fx_tanks": False, GENE: True})

    def test_the_version_is_the_packages(self) -> None:
        self.assertEqual(spw.__version__, tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])


class CommandTests(unittest.TestCase):
    def _run(self, root: Path, gene: object, events: list[dict], owned: object = None) -> tuple[int, list[Path], dict]:
        (root / "gene.json").write_text(json.dumps(gene), encoding="utf-8")
        (root / "x.jfr").write_bytes(b"jfr")
        (root / "mod-ownership.json").write_text(json.dumps(ownership("host") if owned is None else owned), encoding="utf-8")
        with patch("spw.cli.read_events_with_status", return_value=(events, None)) as read:
            code = cli.main(["gene-cost", str(root / "x.jfr"), "--gene", str(root / "gene.json"), "--jfr", str(root / "x.jfr"),
                             "--mod", "host",
                             "--mod-ownership", str(root / "mod-ownership.json"), "--output", str(root / "out"), "--game-version", "0.98.5a-RC10"])
        return code, sorted((root / "out").glob("*.json")) if (root / "out").is_dir() else [], read.call_args.kwargs if read.called else {}

    def test_it_writes_evidence_bridgeforge_reads(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            gene = manifest([CLASS_MEMBER])
            code, written, asked = self._run(Path(folder), gene, session(sample(GENE)))
            evidence = json.loads(written[0].read_text(encoding="utf-8"))
        self.assertEqual((code, evidence_problems(evidence), evidence["verdict"], evidence["kind"]), (0, [], "PASS", "gene-cost"))
        self.assertEqual((evidence["gene"]["identity"], evidence["cost"]["java"]["inclusive"]), (gene["identity"], 1))
        self.assertEqual((evidence["inputs"][0]["path"], evidence["build"]["game_version"]), ("x.jfr", "0.98.5a-RC10"))
        self.assertGreater(asked["stack_depth"], 5)

    def test_a_manifest_it_cannot_read_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, written, _asked = self._run(Path(folder), {**manifest([CLASS_MEMBER]), "identity": "0" * 64}, [])
            self.assertEqual((code, written), (2, []))
            code, written, _asked = self._run(Path(folder), manifest([CLASS_MEMBER]), [], {"findings": []})
        self.assertEqual((code, written), (2, []))


JDK = Path(os.environ["JAVA_HOME"]) / "bin" if os.environ.get("JAVA_HOME") else None
JAVAC = shutil.which("javac", path=str(JDK)) if JDK else shutil.which("javac")

DEEP = """package data.scripts;
public class FxSpawner {
    static double down(int n) { if (n > 0) return Work.down(n - 1) + 1; double x = 0; for (int i = 1; i < 50000; i++) x += Math.sin(i); return x; }
    static class Work { static double down(int n) { return Host.down(n); } }
}
class Host {
    static double down(int n) { if (n > 0) return down(n - 1) + 1; double x = 0; for (int i = 1; i < 50000; i++) x += Math.sin(i); return x; }
    public static void main(String[] a) { double s = 0; long end = System.currentTimeMillis() + 2000; while (System.currentTimeMillis() < end) s += FxSpawner.down(20); System.out.println(s); }
}
"""


@unittest.skipUnless(JAVAC, "needs a JDK (JAVA_HOME or PATH)")
class RealRecordingTests(unittest.TestCase):
    def test_a_gene_class_far_down_the_stack_is_found(self) -> None:
        """`jfr print` gives 5 frames by default: the gene class, 20 calls up from the work, was in 0 of 374 samples."""
        from spw.jfr_events import read_events_with_status

        tools, suffix = Path(JAVAC).parent, Path(JAVAC).suffix
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "FxSpawner.java").write_text(DEEP, encoding="utf-8")
            subprocess.run([JAVAC, "-d", str(root), str(root / "FxSpawner.java")], check=True, capture_output=True)
            subprocess.run([str(tools / f"java{suffix}"), f"-XX:StartFlightRecording=filename={root / 'd.jfr'},settings=profile", "-cp", str(root),
                            "data.scripts.Host"], check=True, capture_output=True)
            events, failure = read_events_with_status(tools / f"jfr{suffix}", root / "d.jfr", ["jdk.ExecutionSample", "jdk.NativeMethodSample"], stack_depth=1024)
        cost = cost_of(events, failure=failure)["java"]
        self.assertGreater(cost["samples"], 0)
        self.assertGreater(cost["inclusive"] / cost["samples"], 0.8)


if __name__ == "__main__":
    unittest.main()
