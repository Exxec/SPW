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
from spw.gene_cost import MIN_SAMPLES, measure
from spw.gene_manifest import evidence_problems, gene_classes, identity

ROOT = Path(__file__).resolve().parent.parent
GENE = "data.scripts.FxSpawner"


def sample(*classes: str, thread: str = "main", truncated: bool = False) -> dict:
    frames = [{"method": {"type": {"name": name}, "name": "run"}} for name in classes]
    return {"type": "jdk.ExecutionSample", "sampledThread": {"javaName": thread}, "stackTrace": {"truncated": truncated, "frames": frames}}


def session(*special: dict) -> list[dict]:
    return [*special, *[sample("com.fs.Engine")] * (MIN_SAMPLES - len(special))]


def manifest(members: list[dict]) -> dict:
    gene = json.loads((ROOT / "tests/fixtures/gene-contract/fixtures/valid-combat-plugin.json").read_text(encoding="utf-8"))
    return {**gene, "members": members, "identity": identity(gene["kind"], members)}


CLASS_MEMBER = {"what": "jar-class", "path": "jars/fx.jar!data/scripts/FxSpawner.class", "sha256": "a" * 64}


class MeasureTests(unittest.TestCase):
    def test_own_code_and_work_it_asks_for_are_counted_apart(self) -> None:
        cost = measure(session(sample("java.util.HashMap", GENE, "com.fs.Engine"), sample("com.fs.Engine", GENE),
                               sample("org.host.Plugin")), None, [GENE])
        self.assertEqual((cost["verdict"], cost["samples_self"], cost["samples_inclusive"], cost["samples_total"]), ("PASS", 1, 2, MIN_SAMPLES))
        self.assertEqual(cost["share_inclusive"], 0.002)
        self.assertIsNone(cost["share_not_seen_below"])

    def test_a_nested_class_is_the_genes_and_a_longer_name_is_not(self) -> None:
        cost = measure(session(sample(f"{GENE}$1"), sample(f"{GENE}Two")), None, [GENE])
        self.assertEqual((cost["samples_inclusive"], cost["by_class"]), (1, {f"{GENE}$1": 1}))

    def test_a_sample_counts_once_however_often_the_gene_is_in_it(self) -> None:
        self.assertEqual(measure(session(sample(GENE, "com.fs.Engine", GENE)), None, [GENE])["samples_inclusive"], 1)

    def test_no_gene_sample_is_a_bound_not_a_zero_cost(self) -> None:
        cost = measure(session(sample("com.fs.Engine", truncated=True)), None, [GENE])
        self.assertEqual((cost["verdict"], cost["share_not_seen_below"], cost["samples_truncated_without_gene"]), ("PASS", 0.003, 1))

    def test_threads_are_kept_apart(self) -> None:
        cost = measure(session(sample(GENE, thread="render"), sample("com.fs.X", thread="render")), None, [GENE])
        self.assertEqual(cost["threads"], {"render": {"samples": 2, "self": 1, "inclusive": 1, "share_inclusive": 0.5}})

    def test_a_failed_read_is_unknown_with_no_figures(self) -> None:
        cost = measure([], "jfr_print_timed_out", [GENE])
        self.assertEqual((cost["verdict"], cost["samples_total"], cost["samples_inclusive"], cost["share_not_seen_below"]), ("UNKNOWN", None, None, None))

    def test_too_few_samples_are_unknown(self) -> None:
        self.assertEqual(measure([sample(GENE)] * (MIN_SAMPLES - 1), None, [GENE])["verdict"], "UNKNOWN")

    def test_a_class_more_than_one_mod_has_is_unknown(self) -> None:
        index = {"class_index": {"data/scripts/FxSpawner": ["host", "donor"]}}
        cost = measure(session(sample(GENE)), None, [GENE], index)
        self.assertEqual(cost["verdict"], "UNKNOWN")
        self.assertIn("donor, host", cost["reasons"][0])
        self.assertEqual(measure(session(sample(GENE)), None, [GENE], {"class_index": {"data/scripts/FxSpawner": ["host"]}})["verdict"], "PASS")

    def test_a_gene_without_classes_is_not_run(self) -> None:
        self.assertEqual(measure(session(), None, [])["verdict"], "NOT_RUN")


class ManifestTests(unittest.TestCase):
    def test_jar_classes_and_loose_scripts_are_the_genes_classes(self) -> None:
        members = [CLASS_MEMBER, {"what": "file", "path": "data/hullmods/fx_tanks.java"}, {"what": "file", "path": "graphics/x.png"},
                   {"what": "csv-row", "path": "data/hullmods/hull_mods.csv [fx.java]"}]
        self.assertEqual(gene_classes({"members": members}), ["data.hullmods.fx_tanks", GENE])

    def test_the_version_is_the_packages(self) -> None:
        self.assertEqual(spw.__version__, tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])


class CommandTests(unittest.TestCase):
    def _run(self, root: Path, gene: object, events: list[dict]) -> tuple[int, list[Path], dict]:
        (root / "gene.json").write_text(json.dumps(gene), encoding="utf-8")
        (root / "x.jfr").write_bytes(b"jfr")
        with patch("spw.cli.read_events_with_status", return_value=(events, None)) as read:
            code = cli.main(["gene-cost", str(root / "x.jfr"), "--gene", str(root / "gene.json"), "--jfr", str(root / "x.jfr"),
                             "--output", str(root / "out"), "--game-version", "0.98.5a-RC10"])
        return code, sorted((root / "out").glob("*.json")) if (root / "out").is_dir() else [], read.call_args.kwargs if read.called else {}

    def test_it_writes_evidence_bridgeforge_reads(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            gene = manifest([CLASS_MEMBER])
            code, written, asked = self._run(Path(folder), gene, session(sample(GENE)))
            evidence = json.loads(written[0].read_text(encoding="utf-8"))
        self.assertEqual((code, evidence_problems(evidence), evidence["verdict"], evidence["kind"]), (0, [], "PASS", "gene-cost"))
        self.assertEqual((evidence["gene"]["identity"], evidence["cost"]["samples_inclusive"]), (gene["identity"], 1))
        self.assertEqual((evidence["inputs"][0]["path"], evidence["build"]["game_version"]), ("x.jfr", "0.98.5a-RC10"))
        self.assertGreater(asked["stack_depth"], 5)

    def test_a_manifest_it_cannot_read_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, written, _asked = self._run(Path(folder), {**manifest([CLASS_MEMBER]), "identity": "0" * 64}, [])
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
            events, failure = read_events_with_status(tools / f"jfr{suffix}", root / "d.jfr", ["jdk.ExecutionSample"], stack_depth=1024)
        cost = measure(events, failure, [GENE])
        self.assertGreater(cost["samples_total"], 0)
        self.assertGreater(cost["share_inclusive"], 0.8)


if __name__ == "__main__":
    unittest.main()
