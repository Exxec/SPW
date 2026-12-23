"""Reader of BridgeForge's gene manifest (`gene.json`, schema 4) and writer of its evidence header (BridgeForge 94.G6).

SPW shares no code with BridgeForge, so the rules are written again here and held to BridgeForge's own fixtures:
`tests/fixtures/gene-contract` is its `docs/contracts/gene`, pinned in `bridgeforge-pins/gene-contract.sha256`.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

GENE_SCHEMA = "bridgeforge-gene"
GENE_SCHEMA_VERSION = 4
WITHDRAWN_VERSIONS = (1, 2, 3)
GENE_KINDS = ("hullmod", "weapon", "wing", "hull", "variant", "shipsystem", "faction", "star-system", "market", "industry",
              "condition", "ability", "rule", "combat-plugin", "campaign-plugin", "custom-start")
MEMBER_KINDS = ("file", "csv-row", "jar-class", "json-entry")
REQUIRED_KEYS = ("schema", "schema_version", "identity", "kind", "anchors", "provides", "members", "needs", "registrations",
                 "conditions", "persistent_state", "build", "provenance", "derived_from", "licence", "phenotype_obligations",
                 "unknowns", "collected_from")
LIST_KEYS = ("anchors", "provides", "registrations", "conditions", "persistent_state", "phenotype_obligations", "collected_from")
ELEMENT_FIELDS = {"registrations": ("locus", "statement"), "conditions": ("kind", "subject"), "persistent_state": ("name", "via")}

EVIDENCE = "bridgeforge-gene-evidence"
EVIDENCE_SCHEMA_VERSION = 1
VERDICTS = ("PASS", "FAIL", "NOT_RUN", "UNKNOWN")
EVIDENCE_KEYS = ("evidence", "schema_version", "kind", "gene", "produced_by", "created_at", "build", "inputs", "verdict")

_HASH = re.compile(r"[0-9a-f]{64}")
_IN_JAR = re.compile(r"^(?P<file>.+?\.jar)!.")
_CSV_ROW = re.compile(r"^(?P<file>.+?\.csv) \[.*\]$", re.IGNORECASE)
_JSON_ENTRY = re.compile(r"^(?P<file>.+?\.json)#/", re.IGNORECASE)


def _is_hash(value: object) -> bool:
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def identity(kind: str, members: list[dict[str, Any]]) -> str:
    """SHA-256 of the kind and the members in (what, path) order; CONTRACT.json's `identity_rule`."""
    ordered = sorted(members, key=lambda member: (member["what"], member["path"]))
    text = f"{kind}\n" + "".join(f"{m['what']}\t{m['path']}\t{m['sha256']}\n" for m in ordered)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _member_problem(member: object) -> str | None:
    if not isinstance(member, dict) or member.get("what") not in MEMBER_KINDS or not _is_text(member.get("path")):
        return "a member is {what, path, sha256} of a known kind"
    path = member["path"]
    if member["what"] == "json-entry":
        file, _separator, pointer = path.partition("#")
        last = pointer.rsplit("/", 1)[-1]
        if not file or not pointer.startswith("/") or last == "-" or last.isdigit():
            return f"{path}: a json-entry path is <file>#<JSON Pointer> to an object key"
    return None if _is_hash(member.get("sha256")) else f"{path}: sha256 is 64 lowercase hex digits"


def _members_problems(gene: dict[str, Any]) -> list[str]:
    members = gene["members"]
    if not isinstance(members, list) or not members:
        return ["members is a non-empty list"]
    problems = [problem for problem in map(_member_problem, members) if problem]
    if problems:
        return problems[:3]
    if len({(m["what"], m["path"]) for m in members}) != len(members):
        problems.append("a member is listed twice")
    if gene["identity"] != identity(str(gene["kind"]), members):
        problems.append("identity does not match the members")
    return problems


def _needs_problems(needs: object) -> list[str]:
    """The two optional lists of `needs`. The fixtures do not cover them; the rules are BridgeForge's `gene.validate`."""
    if not isinstance(needs, dict):
        return []
    problems = []
    genes, donor = needs.get("genes", []), needs.get("donor", [])
    if not isinstance(genes, list) or not all(isinstance(gene, str) and ":" in gene for gene in genes):
        problems.append("needs.genes, when present, is a list of 'kind:id' anchors")
    if not isinstance(donor, list) or not all(_is_text(path) and _path_ok(_member_file(path)) for path in donor):
        problems.append("needs.donor, when present, is a list of member paths")
    return problems


def _derived_ok(derived: object) -> bool:
    return derived is None or (isinstance(derived, dict) and _is_hash(derived.get("identity")) and _is_text(derived.get("by"))
                               and "from_build" in derived and isinstance(derived["from_build"], str | None))


def _licence_problem(licence: object, members: object) -> str | None:
    if not isinstance(licence, dict) or not all(isinstance(licence.get(key), str) for key in ("decision", "mod_decision")):
        return "licence is an object with a decision and a mod_decision"
    local = licence.get("local_only_members")
    if not isinstance(local, list) or not all(isinstance(path, str) for path in local):
        return "licence.local_only_members is a list of member paths"
    if local and licence["decision"] != "LOCAL_ONLY":
        return "a gene with local-only members has the decision LOCAL_ONLY"
    paths = {m["path"] for m in members if isinstance(m, dict) and isinstance(m.get("path"), str)} if isinstance(members, list) else None
    return "licence.local_only_members names a path that is not a member" if paths is not None and not set(local) <= paths else None


def validate(gene: object) -> list[str]:
    """What keeps `gene` from being a schema-4 manifest; empty when it is one. Malformed input gives problems, never an exception."""
    if not isinstance(gene, dict):
        return ["a manifest is a JSON object"]
    problems = [f"missing {key}" for key in REQUIRED_KEYS if key not in gene]
    if problems:
        return problems
    if gene["schema"] != GENE_SCHEMA or type(gene["schema_version"]) is not int or gene["schema_version"] != GENE_SCHEMA_VERSION:
        problems.append(f"schema is {gene['schema']!r} {gene['schema_version']!r}, not {GENE_SCHEMA!r} {GENE_SCHEMA_VERSION}")
    if gene["kind"] not in GENE_KINDS:
        problems.append(f"kind {gene['kind']!r} is unknown")
    problems += [f"{key} is a list" for key in LIST_KEYS if not isinstance(gene[key], list)]
    anchors = gene["anchors"]
    if isinstance(anchors, list) and not (anchors and all(isinstance(a, str) and a.startswith(f"{gene['kind']}:") for a in anchors)):
        problems.append(f"anchors are one or more '{gene['kind']}:<id>' strings")
    for key, fields in (("needs", ("vanilla", "mods")), ("unknowns", ("missing", "suspects"))):
        if not isinstance(gene[key], dict) or not all(isinstance(gene[key].get(field), list) for field in fields):
            problems.append(f"{key} is an object with lists {', '.join(fields)}")
    problems += _needs_problems(gene["needs"])
    problems += [f"{key} is an object" for key in ("build", "provenance") if not isinstance(gene[key], dict)]
    for key, fields in ELEMENT_FIELDS.items():
        rows = gene[key] if isinstance(gene[key], list) else []
        if not all(isinstance(row, dict) and all(_is_text(row.get(field)) for field in fields) for row in rows):
            problems.append(f"each of {key} is an object with non-empty strings {', '.join(fields)}")
    if not _derived_ok(gene["derived_from"]):
        problems.append("derived_from is null or {identity, by, from_build}")
    licence = _licence_problem(gene["licence"], gene["members"])
    return problems + ([licence] if licence else []) + _members_problems(gene)


def _member_file(path: str) -> str:
    """The file a member path names: `x.jar!a/B.class` -> `x.jar`, `t.csv [id]` -> `t.csv`, `s.json#/key` -> `s.json`."""
    match = _IN_JAR.match(path) or _CSV_ROW.match(path) or _JSON_ENTRY.match(path)
    return match["file"] if match else path


def _path_ok(path: object) -> bool:
    return (_is_text(path) and path == path.strip() and "\\" not in path and ":" not in path
            and all(segment not in ("", ".", "..") for segment in path.split("/")))


def _time_ok(value: object) -> bool:
    try:
        return isinstance(value, str) and datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def evidence_problems(evidence: object) -> list[str]:
    """What keeps `evidence` from carrying the contract's schema-1 header; empty when it does."""
    if not isinstance(evidence, dict):
        return ["an evidence file is a JSON object"]
    problems = [f"missing {key}" for key in EVIDENCE_KEYS if key not in evidence]
    if problems:
        return problems
    if evidence["evidence"] != EVIDENCE or type(evidence["schema_version"]) is not int or evidence["schema_version"] != EVIDENCE_SCHEMA_VERSION:
        problems.append("not a schema-1 gene evidence header")
    if not _is_text(evidence["kind"]):
        problems.append("kind is a non-empty string")
    gene = evidence["gene"]
    if not isinstance(gene, dict) or not _is_hash(gene.get("identity")) or type(gene.get("schema_version")) is not int:
        problems.append("gene is {identity, schema_version}")
    elif gene["schema_version"] in WITHDRAWN_VERSIONS:
        problems.append(f"gene schema {gene['schema_version']} is withdrawn")
    produced = evidence["produced_by"]
    if not isinstance(produced, dict) or not all(_is_text(produced.get(key)) for key in ("tool", "version")):
        problems.append("produced_by is {tool, version}")
    if not _time_ok(evidence["created_at"]):
        problems.append("created_at is an ISO 8601 time with its UTC offset")
    build = evidence["build"]
    if not isinstance(build, dict) or not isinstance(build.get("game_version"), str | None):
        problems.append("build is an object whose game_version is a string or null")
    inputs = evidence["inputs"]
    if not isinstance(inputs, list) or not all(isinstance(row, dict) and _is_text(row.get("role")) and _path_ok(row.get("path"))
                                               and _is_hash(row.get("sha256")) for row in inputs):
        problems.append("inputs is a list of {role, relative path, sha256}")
    if evidence["verdict"] not in VERDICTS:
        problems.append(f"verdict is one of {', '.join(VERDICTS)}")
    return problems


def evidence_header(kind: str, gene: dict[str, Any], *, inputs: list[dict[str, str]], verdict: str, version: str,
                    game_version: str | None) -> dict[str, Any]:
    made = {"evidence": EVIDENCE, "schema_version": EVIDENCE_SCHEMA_VERSION, "kind": kind,
            "gene": {"identity": gene["identity"], "schema_version": gene["schema_version"]},
            "produced_by": {"tool": "spw", "version": version},
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "build": {"game_version": game_version}, "inputs": inputs, "verdict": verdict}
    problems = evidence_problems(made)
    if problems:
        raise ValueError("the evidence header does not meet its schema: " + "; ".join(problems))
    return made


def gene_classes(gene: dict[str, Any]) -> dict[str, bool]:
    """{dotted name: is it in a jar} of the classes the gene carries: jar classes (`jars/x.jar!a/B.class`) and loose scripts, which the game
    compiles to the class their path names (`data/hullmods/x.java`)."""
    names: dict[str, bool] = {}
    for member in gene["members"]:
        path = member["path"]
        if member["what"] == "jar-class" and "!" in path and path.endswith(".class"):
            names[path.rsplit("!", 1)[1][: -len(".class")].replace("/", ".")] = True
        elif member["what"] == "file" and path.startswith("data/") and path.endswith(".java"):
            names.setdefault(path[: -len(".java")].replace("/", "."), False)
    return names
