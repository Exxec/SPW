"""BridgeForge's gene contract (GR-1), copied byte for byte and pinned: every fixture is judged here as BridgeForge judges it.

To take a new contract: copy BridgeForge's `docs/contracts/gene` from its main branch with `git archive`, write the SHA-256 of
CONTRACT.json to `bridgeforge-pins/gene-contract.sha256` (`bridgeforge gene sisters` reads it), and make these tests pass."""
import hashlib
import json
import unittest
from pathlib import Path

from spw import gene_manifest

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "tests" / "fixtures" / "gene-contract"
PIN = ROOT / "bridgeforge-pins" / "gene-contract.sha256"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class GeneContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.contract = _load(CONTRACT / "CONTRACT.json")

    def test_the_pinned_contract_is_the_copy_that_is_here(self) -> None:
        self.assertEqual(hashlib.sha256((CONTRACT / "CONTRACT.json").read_bytes()).hexdigest(), PIN.read_text(encoding="ascii").strip())
        files = {p.relative_to(CONTRACT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in CONTRACT.rglob("*") if p.is_file() and p.name != "CONTRACT.json"}
        self.assertEqual(files, self.contract["files"])

    def test_the_reader_knows_the_contracts_kinds_and_versions(self) -> None:
        self.assertEqual(self.contract["schema_version"], gene_manifest.GENE_SCHEMA_VERSION)
        self.assertEqual(tuple(self.contract["withdrawn_versions"]), gene_manifest.WITHDRAWN_VERSIONS)
        self.assertEqual(tuple(_load(CONTRACT / "gene.schema.json")["properties"]["kind"]["enum"]), gene_manifest.GENE_KINDS)

    def test_every_gene_fixture_is_judged_as_bridgeforge_judges_it(self) -> None:
        self.assertEqual(len(self.contract["fixtures"]), 21)
        for name, verdict in self.contract["fixtures"].items():
            with self.subTest(name):
                gene = _load(CONTRACT / "fixtures" / name)
                self.assertEqual(gene_manifest.validate(gene) == [], verdict["valid"])
                if verdict["valid"]:
                    self.assertEqual(gene_manifest.identity(gene["kind"], gene["members"]), verdict["identity"])

    def test_every_evidence_fixture_is_judged_as_bridgeforge_judges_it(self) -> None:
        header = self.contract["evidence_header"]
        about = _load(CONTRACT / header["judged_against"])
        self.assertEqual(len(header["fixtures"]), 8)
        for name, verdict in header["fixtures"].items():
            with self.subTest(name):
                evidence = _load(CONTRACT / "evidence" / name)
                same_gene = (evidence.get("gene") or {}).get("identity") == about["identity"]
                self.assertEqual(gene_manifest.evidence_problems(evidence) == [] and same_gene, verdict["valid"])

    def test_malformed_input_gives_problems_not_an_exception(self) -> None:
        valid = _load(CONTRACT / "fixtures" / "valid-hullmod.json")
        for bad in (None, [], {}, *({**valid, key: wrong} for key in valid for wrong in (None, 3, "x", [3], {}))):
            gene_manifest.validate(bad)
            gene_manifest.evidence_problems(bad)

    def test_malformed_members_and_needs_are_refused_as_bridgeforge_refuses_them(self) -> None:
        valid = _load(CONTRACT / "fixtures" / "valid-hullmod.json")
        member = valid["members"][0]
        for path in (["x"], {"x": 1}, None):  # a list as a path once raised TypeError: unhashable
            self.assertTrue(gene_manifest.validate({**valid, "members": [{**member, "path": path}]}))
        for key, wrong, right in (("genes", (None, "x", ["x"], [3]), [["hull:fx"], []]),
                                  ("donor", (None, "x", ["../x"], ["/x"], ["a/../b.csv [id]"], [3]), [["data/x.csv [a:b]"], ["jars/x.jar!a/B.class"]])):
            for value in wrong:
                with self.subTest(key=key, value=value):
                    self.assertTrue(gene_manifest.validate({**valid, "needs": {**valid["needs"], key: value}}))
            for value in right:
                self.assertEqual(gene_manifest.validate({**valid, "needs": {**valid["needs"], key: value}}), [])


if __name__ == "__main__":
    unittest.main()
