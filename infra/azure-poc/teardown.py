#!/usr/bin/env python3
"""Guarded teardown for the Azure PoC.

Dry run by default: it shows what would be deleted and deletes nothing. To delete, the
owner runs it with ``--execute --confirm <resource-group-name>``. It refuses unless the
resource group is named like the PoC and carries the PoC tags, so it can't delete anything
else in the subscription::

    python infra/azure-poc/teardown.py --subscription <id> --resource-group stm-poc-abc123-rg
    python infra/azure-poc/teardown.py --subscription <id> --resource-group stm-poc-abc123-rg \\
        --execute --confirm stm-poc-abc123-rg
    python infra/azure-poc/teardown.py --subscription <id> --resource-group stm-poc-abc123-rg \\
        --verify-gone

Deleting the resource group deletes every PoC resource, including the database and its
backups (synthetic data only). Key Vault is then purged so no secret survives soft delete.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence

Runner = Callable[[Sequence[str]], str]
RG_PATTERN = re.compile(r"^stm-poc-[a-z0-9]{3,8}-rg$")
REQUIRED_TAGS = {"stm-poc": "true", "data": "synthetic-only"}


def az(args: Sequence[str]) -> str:
    result = subprocess.run(["az", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:300] or f"az {args[0]} failed")
    return result.stdout


def _group(run: Runner, subscription: str, group: str) -> dict | None:
    exists = run(
        ["group", "exists", "--subscription", subscription, "--name", group]
    ).strip()
    if exists != "true":
        return None
    return json.loads(
        run(["group", "show", "--subscription", subscription, "--name", group])
    )


def _vaults_to_purge(run: Runner, subscription: str, group: str) -> list[str]:
    deleted = json.loads(
        run(["keyvault", "list-deleted", "--subscription", subscription])
    )
    names = []
    for vault in deleted:
        vault_id = ((vault.get("properties") or {}).get("vaultId") or "").lower()
        tags = (vault.get("properties") or {}).get("tags") or {}
        if (
            f"/resourcegroups/{group.lower()}/" in vault_id
            and tags.get("stm-poc") == "true"
        ):
            names.append(vault["name"])
    return names


def teardown(
    run: Runner,
    subscription: str,
    group: str,
    *,
    execute: bool,
    confirm: str | None,
    out: Callable[[str], None] = print,
) -> int:
    if not RG_PATTERN.fullmatch(group):
        out("REFUSED: not a PoC resource group name (expected stm-poc-<suffix>-rg).")
        return 1
    info = _group(run, subscription, group)
    if info is None:
        out(f"Resource group {group} does not exist. Nothing to delete.")
        return 0
    tags = info.get("tags") or {}
    missing = [k for k, v in REQUIRED_TAGS.items() if tags.get(k) != v]
    if missing:
        out(
            f"REFUSED: {group} lacks the PoC tags ({', '.join(missing)}). Not deleting it."
        )
        return 1
    resources = json.loads(
        run(
            [
                "resource",
                "list",
                "--subscription",
                subscription,
                "--resource-group",
                group,
            ]
        )
    )
    out(f"{group} contains {len(resources)} resources:")
    for resource in resources:
        out(f"  {resource.get('type')}  {resource.get('name')}")
    if not execute:
        out(
            "Dry run: nothing deleted. Re-run with --execute --confirm <group> to delete."
        )
        return 0
    if confirm != group:
        out("REFUSED: --confirm must repeat the exact resource group name.")
        return 1
    run(["group", "delete", "--subscription", subscription, "--name", group, "--yes"])
    out(f"Deleted resource group {group}.")
    for vault in _vaults_to_purge(run, subscription, group):
        run(["keyvault", "purge", "--subscription", subscription, "--name", vault])
        out(f"Purged soft-deleted Key Vault {vault}.")
    return verify_gone(run, subscription, group, out=out)


def verify_gone(run: Runner, subscription: str, group: str, *, out=print) -> int:
    if _group(run, subscription, group) is not None:
        out(f"NOT GONE: resource group {group} still exists.")
        return 1
    leftovers = _vaults_to_purge(run, subscription, group)
    if leftovers:
        out(
            f"NOT GONE: soft-deleted Key Vault(s) still hold secrets: {', '.join(leftovers)}."
        )
        return 1
    out(
        f"Verified: {group} and its Key Vault are gone. Check Cost Management for 0 new charges."
    )
    return 0


def main(argv: Sequence[str] | None = None, run: Runner = az) -> int:
    parser = argparse.ArgumentParser(description="Guarded teardown for the Azure PoC.")
    parser.add_argument("--subscription", required=True)
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--verify-gone", action="store_true")
    args = parser.parse_args(argv)
    if args.verify_gone:
        return verify_gone(run, args.subscription, args.resource_group)
    return teardown(
        run,
        args.subscription,
        args.resource_group,
        execute=args.execute,
        confirm=args.confirm,
    )


if __name__ == "__main__":
    sys.exit(main())
