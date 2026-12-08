"""Repository hygiene: the n8n workflow, fixtures and config files stay credential-free and fictional."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {".py", ".md", ".json", ".yaml", ".yml", ".toml", ".tf", ".sh", ".html", ".example", ".txt", ""}
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}


def repo_files() -> list[Path]:
    out = []
    for p in ROOT.rglob("*"):
        if p.is_file() and not SKIP_DIRS & set(p.relative_to(ROOT).parts) and p.suffix in TEXT_SUFFIXES:
            out.append(p)
    return out


def test_n8n_workflow_is_importable_and_credential_free():
    wf = json.loads((ROOT / "n8n" / "workflow.json").read_text("utf-8"))
    names = {n["name"] for n in wf["nodes"]}
    assert len(names) == len(wf["nodes"]), "node names must be unique"
    for src, outputs in wf["connections"].items():
        assert src in names
        for branch in outputs["main"]:
            for edge in branch:
                assert edge["node"] in names
    types = {n["type"] for n in wf["nodes"]}
    assert {"n8n-nodes-base.httpRequest", "n8n-nodes-base.if"} <= types
    assert types & {"n8n-nodes-base.emailReadImap", "n8n-nodes-base.webhook"}
    for node in wf["nodes"]:
        for cred in node.get("credentials", {}).values():
            assert cred["id"].startswith("REPLACE_WITH_"), node["name"]
    text = json.dumps(wf)
    urls = re.findall(r"https?://[^\s\"']+", text)
    assert urls and all(u.startswith("http://agent:8080/") for u in urls), urls


def test_no_secret_looking_strings():
    patterns = [r"\bsk-[A-Za-z0-9_-]{16,}", r"AIza[0-9A-Za-z_-]{20,}", r"xox[abp]-[0-9A-Za-z-]{10,}", r"-----BEGIN"]
    for path in repo_files():
        if path.name == "test_repo.py":
            continue
        text = path.read_text("utf-8", errors="ignore")
        for pat in patterns:
            assert not re.search(pat, text), f"{path}: matches {pat}"


def test_env_example_has_no_values_for_secrets():
    for line in (ROOT / ".env.example").read_text("utf-8").splitlines():
        if re.match(r"^[A-Z_]*(KEY|SECRET|TOKEN)=", line):
            value = line.split("=", 1)[1].split("#", 1)[0].strip()
            assert value in ("", "your-key-here"), line


def test_fixture_people_are_fictional():
    allowed_domains = re.compile(r"@([a-z0-9-]+\.)*example\.(com|org|net)$")
    sources = [ROOT / "src" / "smb_agent" / "data" / "seed.json", *sorted((ROOT / "evals" / "cases").glob("*.yaml"))]
    for path in sources:
        text = path.read_text("utf-8")
        data = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
        for email in re.findall(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", json.dumps(data, ensure_ascii=False)):
            assert allowed_domains.search(email), f"{path.name}: {email}"
        for phone in re.findall(r"\+33\s?1(?:[\s.]?\d{2}){4}", text):
            assert re.sub(r"\D", "", phone).startswith("3319900"), f"{path.name}: {phone} outside +33 1 99 00"
        for phone in re.findall(r"\+1[\s-]?\d{3}[\s-]?\d{3}[\s-]?\d{4}", text):
            digits = re.sub(r"\D", "", phone)
            assert digits[4:9] == "55501", f"{path.name}: {phone} outside 555-01xx"
