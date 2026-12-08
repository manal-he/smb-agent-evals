"""Versioned prompt files.

Each prompt lives in ``smb_agent/prompts/<name>.md`` with a front-matter header carrying an
integer ``version``. ``prompts.lock.json`` records the version and a SHA-256 of every prompt.
``tests/test_prompts.py`` fails when a prompt's content changes without a version bump, or when
the lock file is stale; the eval baseline records prompt versions too, so a prompt change also
forces a fresh, reviewed eval baseline in the same pull request.

Update the lock after an intentional change with ``smb-agent prompts lock``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from string import Template

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
LOCK_FILE = PROMPT_DIR / "prompts.lock.json"
_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.S)


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    description: str
    template: str
    sha256: str

    @property
    def ref(self) -> str:
        return f"{self.name}@v{self.version}"

    def render(self, **values: str) -> str:
        return Template(self.template).substitute(values)


def parse_prompt(path: Path) -> Prompt:
    text = path.read_text("utf-8").replace("\r\n", "\n")
    match = _FRONT_MATTER.match(text)
    if not match:
        raise ValueError(f"{path.name}: missing front matter")
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    if meta.get("name") != path.stem:
        raise ValueError(f"{path.name}: front-matter name must be {path.stem!r}")
    return Prompt(
        name=meta["name"],
        version=int(meta["version"]),
        description=meta.get("description", ""),
        template=match.group(2),
        # Hash the whole file (header included) with normalised newlines.
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


@lru_cache
def load_prompts() -> dict[str, Prompt]:
    return {p.stem: parse_prompt(p) for p in sorted(PROMPT_DIR.glob("*.md"))}


def get_prompt(name: str) -> Prompt:
    return load_prompts()[name]


def prompt_versions() -> dict[str, int]:
    return {name: p.version for name, p in load_prompts().items()}


def read_lock() -> dict[str, dict[str, object]]:
    if not LOCK_FILE.exists():
        return {}
    data: dict[str, dict[str, object]] = json.loads(LOCK_FILE.read_text("utf-8"))
    return data


def lock_problems() -> list[str]:
    """Human-readable reasons the prompt files and the lock disagree (empty list = consistent)."""
    lock = read_lock()
    problems = []
    for name, prompt in load_prompts().items():
        entry = lock.get(name)
        if entry is None:
            problems.append(f"{name}: not in prompts.lock.json (run `smb-agent prompts lock`)")
            continue
        locked_version = entry.get("version")
        if entry.get("sha256") != prompt.sha256:
            if locked_version == prompt.version:
                problems.append(
                    f"{name}: content changed but version is still {prompt.version}; bump `version:` in "
                    f"{name}.md, then run `smb-agent prompts lock` and refresh the eval baseline"
                )
            else:
                problems.append(f"{name}: version bumped to {prompt.version}; run `smb-agent prompts lock`")
        elif locked_version != prompt.version:
            problems.append(f"{name}: lock says v{locked_version}, file says v{prompt.version}")
    for name in lock:
        if name not in load_prompts():
            problems.append(f"{name}: in prompts.lock.json but the prompt file is gone")
    return problems


def write_lock() -> dict[str, dict[str, object]]:
    lock = read_lock()
    data: dict[str, dict[str, object]] = {}
    for name, p in load_prompts().items():
        old = lock.get(name)
        if old and old.get("sha256") != p.sha256 and old.get("version") == p.version:
            raise ValueError(f"{name}: content changed without a version bump; edit `version:` first")
        data[name] = {"version": p.version, "sha256": p.sha256}
    LOCK_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    return data
