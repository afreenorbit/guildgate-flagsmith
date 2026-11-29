#!/usr/bin/env python3
"""Flag-debt cleanup with the Flagsmith CLI: scan, archive (after a human says yes), verify, undo.

Every read and write goes through the `flagsmith` CLI (v2), so it works against
Flagsmith SaaS and self-hosted alike, with whatever credentials the CLI already has.
Output is a few compact lines on purpose: it is read by an agent, and tokens count.

    flag_debt.py scan  [--days 30] [--envs staging,production] [--protect PREFIX ...]
    flag_debt.py apply --code <code from scan>      # archive the candidates, then verify
    flag_debt.py undo                               # unarchive what `apply` archived

A flag is a candidate only if, in every environment checked, it:
  - has not changed for --days (environment default, segment and identity overrides);
  - has no segment or identity overrides (nothing is mid-rollout or targeted);
  - is in the same on/off state with the same value (fully shipped, or fully dead);
  - is not multivariate (usually a live experiment) and not under a --protect prefix.
Archiving is reversible, and Flagsmith keeps serving archived flags to SDKs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

# One fixed place, whatever directory the agent runs from, so `undo` always finds it.
PLAN = Path(
    os.environ.get("FLAG_DEBT_PLAN") or Path.home() / ".flagsmith-flag-debt-plan.json"
)


def cli(*args: str) -> object:
    """Run the Flagsmith CLI and return its parsed JSON output."""
    # FLAGSMITH_CLI overrides the command, e.g. "npx @flagsmith/cli" or a Docker wrapper.
    # Quote paths with spaces: FLAGSMITH_CLI='"C:/Program Files/Git/bin/bash.exe" ./flagsmith'
    raw = shlex.split(os.environ.get("FLAGSMITH_CLI", ""), posix=os.name != "nt")
    command = [part.strip('"') for part in raw]
    if not command:
        exe = shutil.which("flagsmith")
        if exe is None:
            sys.exit(
                "flagsmith CLI not found: https://docs.flagsmith.com/integrating-with-flagsmith/CLI"
            )
        command = [exe]
    done = subprocess.run(
        [*command, *args, "--json", "--no-input"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        sys.exit(
            f"flagsmith {' '.join(args)} failed: {(done.stderr or done.stdout).strip()[:300]}"
        )
    return json.loads(done.stdout or "null")


def when(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw)  # 3.11+ reads "Z" if raw else None


def scan(args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    env_rows = cli("environment", "list")
    environments = {e["name"]: e["api_key"] for e in env_rows}
    env_ids = {e["name"]: e["id"] for e in env_rows}
    wanted = (
        [e.strip() for e in args.envs.split(",")] if args.envs else list(environments)
    )
    missing = [e for e in wanted if e not in environments]
    if missing:
        sys.exit(
            f"unknown environment(s): {', '.join(missing)}; have: {', '.join(environments)}"
        )
    features = {f["name"]: f for f in cli("feature", "list")}

    flags: dict[str, dict[str, dict]] = {}  # feature -> env -> row from `flag list`
    changed: dict[int, datetime] = {}  # feature id -> last change anywhere checked
    for env in wanted:
        key = environments[env]
        for row in cli("flag", "list", "-e", key):
            flags.setdefault(row["feature"], {})[env] = row
        # Defaults *and* segment overrides, each with its updated_at (the per-environment
        # featurestates endpoint returns only the defaults).
        states = cli(
            "api",
            f"api/v1/features/featurestates/?environment={env_ids[env]}&page_size=1000",
        )
        for state in states.get("results", []):
            stamp = when(state.get("updated_at"))
            if stamp and stamp > changed.get(
                state["feature"], datetime.min.replace(tzinfo=UTC)
            ):
                changed[state["feature"]] = stamp

    stale, kept = [], []
    for name in sorted(flags):
        feature, rows = features.get(name, {}), flags[name]
        idle = (
            (now - changed[feature["id"]]).days
            if feature.get("id") in changed
            else None
        )
        states = {(r["enabled"], json.dumps(r.get("value"))) for r in rows.values()}
        overrides = sum(
            r["segment_overrides"] + r["identity_overrides"] for r in rows.values()
        )
        refs = max(r.get("code_references", 0) for r in rows.values())
        if any(name.startswith(p) for p in args.protect):
            kept.append((name, "protected"))
        elif feature.get("type") == "multivariate":
            kept.append((name, "multivariate (experiment?)"))
        elif idle is None or idle < args.days:
            kept.append((name, f"changed {idle if idle is not None else '?'}d ago"))
        elif overrides:
            kept.append((name, f"{overrides} override(s)"))
        elif len(states) > 1:
            kept.append((name, "differs between environments"))
        else:
            on = next(iter(states))[0]
            stale.append({"name": name, "on": on, "idle": idle, "refs": refs})

    code = hashlib.sha256(json.dumps([s["name"] for s in stale]).encode()).hexdigest()[
        :6
    ]
    PLAN.write_text(
        json.dumps(
            {"code": code, "envs": wanted, "stale": stale, "archived": []}, indent=1
        )
    )
    print(f"checked {len(flags)} flags in {', '.join(wanted)}; idle >= {args.days}d")
    for s in stale:
        what = (
            "ON everywhere: remove old code path"
            if s["on"]
            else "OFF everywhere: dead code"
        )
        refs = f"; {s['refs']} code ref(s)" if s["refs"] else ""
        print(f"  ARCHIVE {s['name']}: idle {s['idle']}d, {what}{refs}")
    print(
        "  kept: " + "; ".join(f"{n} ({why})" for n, why in kept)
        if kept
        else "  kept: none"
    )
    if stale:
        print(
            f"confirm code: {code}  (a human must approve before: flag_debt.py apply --code {code})"
        )
    else:
        print("nothing to archive")


def load() -> dict:
    if not PLAN.exists():
        sys.exit("no scan yet: run `flag_debt.py scan` first")
    return json.loads(PLAN.read_text())


def apply(args: argparse.Namespace) -> None:
    plan = load()
    if args.code != plan["code"]:
        sys.exit(
            "confirm code does not match the latest scan; scan again and ask the human"
        )
    environments = {e["name"]: e["api_key"] for e in cli("environment", "list")}
    for flag in plan["stale"]:
        cli("feature", "update", flag["name"], "--archive", "--yes")
        plan["archived"].append(flag["name"])
        PLAN.write_text(json.dumps(plan, indent=1))  # record as we go, so undo is exact
    active = {f["name"] for f in cli("feature", "list")}
    every = {f["name"] for f in cli("feature", "list", "--include-archived")}
    archived = every - active
    served = 0
    for name in plan["archived"]:
        for env in plan["envs"]:
            row = cli("evaluate", name, "-e", environments[env])
            served += row is not None
    ok = set(plan["archived"]) <= archived
    print(
        f"archived {len(plan['archived'])}: {', '.join(plan['archived'])} "
        f"({'verified archived' if ok else 'NOT ALL ARCHIVED, check'}); "
        f"still served to SDKs in {served}/{len(plan['archived']) * len(plan['envs'])} checks"
    )
    print("undo: flag_debt.py undo")


def undo(args: argparse.Namespace) -> None:
    plan = load()
    for name in plan["archived"]:
        cli("feature", "update", name, "--unarchive", "--yes")
    print(
        f"unarchived {len(plan['archived'])}: {', '.join(plan['archived']) or 'none'}"
    )
    plan["archived"] = []
    PLAN.write_text(json.dumps(plan, indent=1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--envs", help="comma-separated environment names (default: all)")
    s.add_argument(
        "--protect", action="append", default=[], help="name prefix never archived"
    )
    a = sub.add_parser("apply")
    a.add_argument("--code", required=True, help="the confirm code printed by scan")
    sub.add_parser("undo")
    args = parser.parse_args()
    {"scan": scan, "apply": apply, "undo": undo}[args.command](args)


if __name__ == "__main__":
    main()
