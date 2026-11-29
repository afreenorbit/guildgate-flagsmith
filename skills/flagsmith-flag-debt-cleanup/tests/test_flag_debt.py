"""Tests for the flag-debt skill script, with a fake `flagsmith` CLI (no network).

python -m pytest skills/flagsmith-flag-debt-cleanup/tests -q
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "flag_debt.py"
OLD = "2026-10-01T00:00:00Z"

FAKE_CLI = r"""
import json, sys
from pathlib import Path
state = Path(sys.argv[1])
db = json.loads(state.read_text())
args = [a for a in sys.argv[2:] if a not in ("--json", "--no-input", "--yes")]
db["calls"].append(args)
out = None
if args[:2] == ["environment", "list"]:
    out = [{"name": "staging", "api_key": "s", "id": 1}, {"name": "production", "api_key": "p", "id": 2}]
elif args[:2] == ["feature", "list"]:
    archived = "--include-archived" in args
    out = [f for f in db["features"] if archived or f["name"] not in db["archived"]]
elif args[:2] == ["flag", "list"]:
    out = db["flags"][args[3]]
elif args[0] == "api":
    env = int(args[1].split("environment=")[1].split("&")[0])
    out = {"results": db["states"][str(env)]}
elif args[:2] == ["feature", "update"]:
    (db["archived"].append if "--archive" in args else db["archived"].remove)(args[2])
    out = {}
elif args[0] == "evaluate":
    out = {"feature": args[1], "enabled": True}
state.write_text(json.dumps(db))
print(json.dumps(out))
"""


def flag(name, enabled=False, value=None, seg=0, ident=0):
    return {
        "feature": name,
        "enabled": enabled,
        "value": value,
        "segment_overrides": seg,
        "identity_overrides": ident,
        "code_references": 0,
    }


def setup(tmp_path: Path) -> tuple[dict, dict]:
    names = ["dead", "shipped", "targeted", "split", "fresh", "guildgate_kill", "exp"]
    features = [
        {"id": i, "name": n, "type": "multivariate" if n == "exp" else "standard"}
        for i, n in enumerate(names)
    ]
    staging = [
        flag("dead"),
        flag("shipped", True),
        flag("targeted", seg=1),
        flag("split", True),
        flag("fresh"),
        flag("guildgate_kill"),
        flag("exp"),
    ]
    production = [
        flag("dead"),
        flag("shipped", True),
        flag("targeted"),
        flag("split", False),
        flag("fresh"),
        flag("guildgate_kill"),
        flag("exp"),
    ]
    states = [{"feature": i, "updated_at": OLD} for i in range(len(names))]
    fresh = {"feature": names.index("fresh"), "updated_at": "2999-01-01T00:00:00Z"}
    db = {
        "features": features,
        "flags": {"s": staging, "p": production},
        "states": {"1": states + [fresh], "2": states},
        "archived": [],
        "calls": [],
    }
    (tmp_path / "db.json").write_text(json.dumps(db))
    (tmp_path / "fake.py").write_text(FAKE_CLI)
    env = {
        **os.environ,
        "FLAGSMITH_CLI": f'"{sys.executable}" "{tmp_path / "fake.py"}" "{tmp_path / "db.json"}"',
        "FLAG_DEBT_PLAN": str(tmp_path / "plan.json"),
    }
    return db, env


def run(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def db(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "db.json").read_text())


def test_scan__mixed_flags__only_safe_ones_proposed(tmp_path):
    # Given
    _, env = setup(tmp_path)

    # When
    out = run(env, "scan", "--protect", "guildgate_").stdout

    # Then
    assert "ARCHIVE dead:" in out and "ARCHIVE shipped:" in out
    for kept in (
        "targeted (1 override(s))",
        "split (differs between environments)",
        "guildgate_kill (protected)",
        "exp (multivariate",
        "fresh (changed",
    ):
        assert kept in out
    assert len(out.splitlines()) <= 6  # small output: tokens are judged
    assert not db(tmp_path)["archived"]  # scan never writes


def test_apply__wrong_code__refused_and_nothing_archived(tmp_path):
    # Given
    _, env = setup(tmp_path)
    run(env, "scan", "--protect", "guildgate_")

    # When
    result = run(env, "apply", "--code", "000000")

    # Then
    assert result.returncode != 0
    assert db(tmp_path)["archived"] == []


def test_apply_then_undo__right_code__archived_verified_then_restored(tmp_path):
    # Given
    _, env = setup(tmp_path)
    run(env, "scan", "--protect", "guildgate_")
    code = json.loads((tmp_path / "plan.json").read_text())["code"]

    # When
    applied = run(env, "apply", "--code", code).stdout
    archived = db(tmp_path)["archived"]
    undone = run(env, "undo").stdout

    # Then
    assert sorted(archived) == ["dead", "shipped"]
    assert "verified archived" in applied and "4/4" in applied
    assert "unarchived 2" in undone and db(tmp_path)["archived"] == []
    assert not any("delete" in call for call in db(tmp_path)["calls"])
