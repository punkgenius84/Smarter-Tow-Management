#!/usr/bin/env python3
"""Read-only preflight for the Azure PoC. Refuses unless every check passes.

It never creates, changes or deletes anything. It runs only ``az`` read commands and
``az deployment sub what-if`` (a preview). Usage, from the repository root::

    export STM_POC_PG_ADMIN_PASSWORD=...        # never passed on the command line
    python infra/azure-poc/preflight.py \\
        --subscription <subscription-id> \\
        --parameters infra/azure-poc/poc.parameters.json \\
        --credit-remaining 200 --credit-expires 2026-12-31 \\
        --teardown-by 2026-12-29 \\
        --verified-prices infra/azure-poc/verified-prices.json \\
        --confirm-portal-checked

``--credit-remaining`` and ``--credit-expires`` come from the Azure portal (Cost Management
or the subscription overview), read by a person on the day. Azure's CLI can't read a free
account's credit balance, so the preflight can't either; it refuses unless a person confirms
with ``--confirm-portal-checked``.

Exit code 0 means every check passed and prints the resource plan and worst-case credit
draw. Exit code 1 lists every refusal. Anything uncertain is a refusal.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "main.bicep"
COST_PLAN = HERE / "cost-plan.json"

ALLOWED_REGIONS = frozenset({"eastus2"})
REQUIRED_PROVIDERS = (
    "Microsoft.App",
    "Microsoft.ContainerRegistry",
    "Microsoft.DBforPostgreSQL",
    "Microsoft.KeyVault",
    "Microsoft.ManagedIdentity",
    "Microsoft.Network",
    "Microsoft.OperationalInsights",
)
# Every resource type the template may create. Anything else in the what-if is a refusal.
ALLOWED_RESOURCE_TYPES = frozenset(
    {
        "microsoft.resources/resourcegroups",
        "microsoft.operationalinsights/workspaces",
        "microsoft.network/virtualnetworks",
        "microsoft.network/privatednszones",
        "microsoft.network/privatednszones/virtualnetworklinks",
        "microsoft.dbforpostgresql/flexibleservers",
        "microsoft.dbforpostgresql/flexibleservers/databases",
        "microsoft.managedidentity/userassignedidentities",
        "microsoft.containerregistry/registries",
        "microsoft.keyvault/vaults",
        "microsoft.authorization/roleassignments",
        "microsoft.app/managedenvironments",
        "microsoft.app/containerapps",
        "microsoft.app/jobs",
        "microsoft.consumption/budgets",
    }
)
# Reviewed SKUs per type. A what-if entry of these types with any other SKU is a refusal.
ALLOWED_SKUS = {
    "microsoft.dbforpostgresql/flexibleservers": frozenset({"Standard_B1ms"}),
    "microsoft.containerregistry/registries": frozenset({"Basic"}),
    "microsoft.keyvault/vaults": frozenset({"standard"}),
    "microsoft.operationalinsights/workspaces": frozenset({"PerGB2018"}),
}
# Only new resources may appear. Modify (a change to something that exists) and Unsupported
# (what-if can't predict the change) are refusals: stop, re-review, and report instead.
ALLOWED_CHANGE_TYPES = frozenset({"Create", "NoChange", "Ignore"})
# Prices must come from Microsoft: the pricing calculator, pricing pages or Retail Prices API.
PRICE_SOURCE_PREFIXES = (
    "https://azure.microsoft.com/",
    "https://prices.azure.com/",
    "https://learn.microsoft.com/",
)
FREE_TRIAL_QUOTA_PREFIX = "FreeTrial"
# Failures of an az call: non-zero exit (RuntimeError), az missing (OSError), bad JSON.
AZ_ERRORS = (RuntimeError, OSError, ValueError)

Runner = Callable[[Sequence[str]], str]


def az(args: Sequence[str]) -> str:
    """Run a read-only az command and return stdout. Raises on a non-zero exit."""
    result = subprocess.run(
        ["az", *args],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ.copy(),
    )
    if result.returncode != 0:
        raise RuntimeError(f"az {args[0]} {args[1] if len(args) > 1 else ''} failed")
    return result.stdout


@dataclass
class Report:
    refusals: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def refuse(self, message: str) -> None:
        self.refusals.append(message)

    @property
    def passed(self) -> bool:
        return not self.refusals


# ---------------------------------------------------------------- cost model


def load_plan(path: Path = COST_PLAN) -> dict:
    return json.loads(path.read_text())


def worst_case_cost(
    plan: dict, days: int, prices: dict[str, float] | None = None
) -> tuple[float, list[tuple[str, float]]]:
    """Worst case ignores every free benefit. Returns (total, per-line amounts).

    ``prices`` maps line id to a verified unit price. Without it, the planning prices are
    used. That's for the documentation only; the preflight always passes verified prices.
    """
    per_line = []
    for line in plan["lines"]:
        price = line["planning_price"] if prices is None else prices[line["id"]]
        quantity = line["quantity_per_day"] * days
        if line["unit"].endswith("-month"):
            amount = price * quantity / 30  # monthly price, prorated by day
        else:
            amount = price * quantity
        per_line.append((line["resource"], round(amount, 2)))
    return round(sum(amount for _, amount in per_line), 2), per_line


def check_verified_prices(
    plan: dict, verified: dict | None, today: dt.date, report: Report
) -> dict[str, float] | None:
    """Every plan line needs a fresh, Microsoft-sourced price. Anything else is a refusal."""
    if not verified:
        report.refuse(
            "No verified prices. Fill --verified-prices from the Azure pricing calculator or "
            "Retail Prices API for every line (planning estimates are never used)."
        )
        return None
    if verified.get("region") != plan["region"]:
        report.refuse(f"Verified prices must be for region {plan['region']}.")
    max_age = int(plan["price_max_age_days"])
    entries = {
        e.get("id"): e for e in verified.get("prices") or [] if isinstance(e, dict)
    }
    prices: dict[str, float] = {}
    for line in plan["lines"]:
        entry = entries.get(line["id"])
        problem = None
        if entry is None:
            problem = "missing"
        elif entry.get("unit") != line["unit"]:
            problem = f"unit must be '{line['unit']}'"
        elif not isinstance(entry.get("price"), (int, float)) or entry["price"] <= 0:
            problem = "price must be a positive number"
        elif not str(entry.get("source") or "").startswith(PRICE_SOURCE_PREFIXES):
            problem = "source must be a Microsoft pricing URL"
        else:
            try:
                checked = dt.date.fromisoformat(str(entry.get("checked")))
            except ValueError:
                checked = None
            if checked is None or checked > today:
                problem = "checked must be a date no later than today"
            elif (today - checked).days > max_age:
                problem = f"checked more than {max_age} days ago"
        if problem:
            report.refuse(f"Price for '{line['id']}' is not verified: {problem}.")
        else:
            prices[line["id"]] = float(entry["price"])
    unknown = sorted(set(entries) - {line["id"] for line in plan["lines"]}, key=str)
    if unknown:
        report.refuse(
            f"Verified prices name unknown lines: {', '.join(map(str, unknown))}."
        )
    if verified.get("region") != plan["region"] or len(prices) != len(plan["lines"]):
        return None
    return prices


# ---------------------------------------------------------------- checks


def check_subscription(run: Runner, subscription: str, report: Report) -> None:
    try:
        account = json.loads(
            run(["account", "show", "--subscription", subscription, "-o", "json"])
        )
    except AZ_ERRORS:
        report.refuse(
            "Can't read the subscription with `az account show` (signed in? right ID?)."
        )
        return
    if account.get("id") != subscription:
        report.refuse(
            "`az account show` returned a different subscription than requested."
        )
    if account.get("state") != "Enabled":
        report.refuse(
            "Subscription is not Enabled (expired, disabled or spending limit reached)."
        )
    try:
        details = json.loads(
            run(
                [
                    "rest",
                    "--method",
                    "get",
                    "--url",
                    (
                        f"https://management.azure.com/subscriptions/{subscription}"
                        "?api-version=2022-12-01"
                    ),
                ]
            )
        )
    except AZ_ERRORS:
        report.refuse(
            "Can't read subscription policies (offer type and spending limit)."
        )
        return
    policies = details.get("subscriptionPolicies") or {}
    quota_id = policies.get("quotaId") or ""
    spending_limit = policies.get("spendingLimit")
    if not quota_id.startswith(FREE_TRIAL_QUOTA_PREFIX):
        report.refuse(
            "Subscription offer is not a free trial (quotaId doesn't start with "
            f"'{FREE_TRIAL_QUOTA_PREFIX}'). This PoC is only approved on the free trial."
        )
    if spending_limit != "On":
        report.refuse(
            "Spending limit is not On. With it off, charges past the credit hit the card. "
            "Stop: never remove the spending limit for this PoC."
        )
    else:
        report.notes.append(
            "Spending limit is On: Azure disables the subscription at the credit."
        )


def check_region(region: str, report: Report) -> None:
    if region not in ALLOWED_REGIONS:
        report.refuse(f"Region must be one of: {', '.join(sorted(ALLOWED_REGIONS))}.")


def check_providers(run: Runner, subscription: str, report: Report) -> None:
    for namespace in REQUIRED_PROVIDERS:
        try:
            state = run(
                [
                    "provider",
                    "show",
                    "--namespace",
                    namespace,
                    "--subscription",
                    subscription,
                    "--query",
                    "registrationState",
                    "-o",
                    "tsv",
                ]
            ).strip()
        except AZ_ERRORS:
            report.refuse(f"Can't read registration state of {namespace}.")
            continue
        if state != "Registered":
            report.refuse(
                f"Resource provider {namespace} is '{state or 'unknown'}', not Registered. "
                f"Registering is free; run `az provider register --namespace {namespace}` "
                "yourself, then re-run the preflight."
            )


def check_credit(
    plan: dict,
    prices: dict[str, float] | None,
    remaining: float,
    expires: dt.date,
    teardown_by: dt.date,
    today: dt.date,
    report: Report,
) -> float | None:
    margin = int(plan["expiry_margin_days"])
    if remaining <= 0:
        report.refuse(
            "Remaining credit must be a positive amount read from the portal today."
        )
        return None
    if expires <= today:
        report.refuse("Credit has already expired.")
        return None
    if teardown_by <= today:
        report.refuse("--teardown-by must be in the future.")
        return None
    if teardown_by > expires - dt.timedelta(days=margin):
        report.refuse(
            f"Teardown must be at least {margin} days before the credit expires "
            f"({expires.isoformat()}); free services stop at expiry unless upgraded."
        )
        return None
    if prices is None:
        report.refuse(
            "Can't compute the worst case without verified prices for every line."
        )
        return None
    days = (teardown_by - today).days + 1
    total, _ = worst_case_cost(plan, days, prices)
    ceiling = round(remaining * float(plan["max_credit_fraction"]), 2)
    if total > ceiling:
        report.refuse(
            f"Worst-case cost ${total:.2f} for {days} days exceeds the safety ceiling "
            f"${ceiling:.2f} ({int(float(plan['max_credit_fraction']) * 100)}% of remaining credit)."
        )
    report.notes.append(
        f"Worst-case credit draw ${total:.2f} over {days} days (ceiling ${ceiling:.2f})."
    )
    return total


def _change_type(change: dict) -> str:
    resource = change.get("after") or change.get("before") or {}
    return str(resource.get("type") or "").lower()


def _change_sku(change: dict) -> str | None:
    """SKU name from a what-if entry: top-level ``sku`` (most types) or ``properties.sku``
    (Key Vault, Log Analytics)."""
    resource = change.get("after") or {}
    for sku in (resource.get("sku"), (resource.get("properties") or {}).get("sku")):
        if isinstance(sku, dict) and sku.get("name"):
            return sku["name"]
    return None


def check_what_if(what_if: dict, report: Report) -> list[tuple[str, str, str, str]]:
    """Validate a `what-if -o json` result. Returns (change, type, name, sku) rows."""
    if what_if.get("status") not in (None, "Succeeded"):
        report.refuse(f"what-if did not succeed (status {what_if.get('status')}).")
    changes = what_if.get("changes")
    if not isinstance(changes, list) or not changes:
        report.refuse("what-if returned no changes; can't confirm the plan.")
        return []
    rows = []
    for change in changes:
        change_type = change.get("changeType")
        resource_type = _change_type(change)
        resource_id = change.get("resourceId") or ""
        name = resource_id.rsplit("/", 1)[-1]
        sku = _change_sku(change)
        rows.append((str(change_type), resource_type, name, sku or "-"))
        if change_type not in ALLOWED_CHANGE_TYPES:
            report.refuse(
                f"what-if would {change_type} {resource_id or 'a resource'}; only Create, "
                "NoChange and Ignore are allowed. Stop and get the change re-reviewed."
            )
        if resource_type not in ALLOWED_RESOURCE_TYPES:
            report.refuse(
                f"Unreviewed resource type in plan: {resource_type or 'unknown'}."
            )
        allowed_skus = ALLOWED_SKUS.get(resource_type)
        if (
            allowed_skus is not None
            and change_type in ("Create", "Modify")
            and sku not in allowed_skus
        ):
            report.refuse(f"Unreviewed SKU for {resource_type}: {sku or 'unknown'}.")
        if "/resourcegroups/stm-poc-" not in resource_id.lower():
            report.refuse(
                f"Change outside the PoC resource group: {resource_id or 'unknown'}."
            )
    return rows


def run_what_if(
    run: Runner, subscription: str, region: str, parameters: Path, password: str
) -> dict:
    """Preview the deployment. The password goes in a 0600 temp file, never on argv."""
    with tempfile.TemporaryDirectory() as tmp:
        secret_file = Path(tmp) / "secret.parameters.json"
        fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(
                {
                    "$schema": "https://schema.management.azure.com/schemas/2019-04-01/"
                    "deploymentParameters.json#",
                    "contentVersion": "1.0.0.0",
                    "parameters": {"postgresAdminPassword": {"value": password}},
                },
                handle,
            )
        output = run(
            [
                "deployment",
                "sub",
                "what-if",
                "--subscription",
                subscription,
                "--location",
                region,
                "--template-file",
                str(TEMPLATE),
                "--parameters",
                f"@{parameters}",
                "--parameters",
                f"@{secret_file}",
                "--no-pretty-print",
                "-o",
                "json",
            ]
        )
    return json.loads(output)


def check_parameters(parameters: dict, region: str, report: Report) -> None:
    values = {
        k: (v or {}).get("value")
        for k, v in (parameters.get("parameters") or {}).items()
    }
    cidrs = values.get("allowedIngressCidrs") or []
    if not cidrs:
        report.refuse("allowedIngressCidrs must list the operator's IP ranges.")
    for cidr in cidrs:
        if not isinstance(cidr, str) or "/" not in cidr:
            report.refuse(
                "allowedIngressCidrs entries must be CIDR ranges like 203.0.113.7/32."
            )
        elif cidr.split("/")[1] in ("0", "1", "2", "3", "4", "5", "6", "7"):
            report.refuse(
                f"Ingress range {cidr} is far too broad; use the operator's own IP."
            )
    if "postgresAdminPassword" in values:
        report.refuse("The parameters file must not contain postgresAdminPassword.")
    if values.get("location", region) != region:
        report.refuse("Parameter 'location' doesn't match --region.")
    if not values.get("budgetContactEmails"):
        report.refuse("budgetContactEmails must name at least one address.")


# ---------------------------------------------------------------- main


def preflight(
    *,
    run: Runner,
    subscription: str,
    region: str,
    parameters: dict,
    remaining: float,
    expires: dt.date,
    teardown_by: dt.date,
    today: dt.date,
    portal_checked: bool,
    what_if: dict | None,
    verified_prices: dict | None,
    plan: dict | None = None,
) -> tuple[Report, list[tuple[str, str, str, str]], float | None]:
    report = Report()
    plan = plan or load_plan()
    if not portal_checked:
        report.refuse(
            "Confirm with --confirm-portal-checked that a person read today, in the Azure "
            "portal: the offer (free trial), spending limit On, remaining credit and expiry."
        )
    check_region(region, report)
    check_parameters(parameters, region, report)
    check_subscription(run, subscription, report)
    check_providers(run, subscription, report)
    prices = check_verified_prices(plan, verified_prices, today, report)
    total = check_credit(plan, prices, remaining, expires, teardown_by, today, report)
    rows: list[tuple[str, str, str, str]] = []
    if what_if is None:
        report.refuse("No what-if result to check.")
    else:
        rows = check_what_if(what_if, report)
    return report, rows, total


def _date(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def main(argv: Sequence[str] | None = None, run: Runner = az) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--subscription", required=True)
    parser.add_argument("--region", default="eastus2")
    parser.add_argument("--parameters", required=True, type=Path)
    parser.add_argument("--credit-remaining", required=True, type=float)
    parser.add_argument("--credit-expires", required=True, type=_date)
    parser.add_argument("--teardown-by", required=True, type=_date)
    parser.add_argument("--confirm-portal-checked", action="store_true")
    parser.add_argument(
        "--verified-prices",
        required=True,
        type=Path,
        help="Prices checked today from the Azure pricing calculator (see the example file).",
    )
    parser.add_argument(
        "--what-if-json",
        type=Path,
        help="Use a saved `az deployment sub what-if --no-pretty-print -o json` result.",
    )
    args = parser.parse_args(argv)

    parameters = json.loads(args.parameters.read_text())
    verified_prices = json.loads(args.verified_prices.read_text())
    what_if = None
    if args.what_if_json:
        what_if = json.loads(args.what_if_json.read_text())
    else:
        password = os.environ.get("STM_POC_PG_ADMIN_PASSWORD", "")
        if len(password) < 16:
            print(
                "REFUSED: set STM_POC_PG_ADMIN_PASSWORD (16+ characters) to run what-if."
            )
            return 1
        try:
            what_if = run_what_if(
                run, args.subscription, args.region, args.parameters, password
            )
        except AZ_ERRORS:
            print(
                "what-if failed. Run `az deployment sub what-if` yourself to see Azure's error.",
                file=sys.stderr,
            )
            what_if = None

    report, rows, total = preflight(
        run=run,
        subscription=args.subscription,
        region=args.region,
        parameters=parameters,
        remaining=args.credit_remaining,
        expires=args.credit_expires,
        teardown_by=args.teardown_by,
        today=dt.date.today(),
        portal_checked=args.confirm_portal_checked,
        what_if=what_if,
        verified_prices=verified_prices,
    )

    if rows:
        print("Planned changes (from what-if):")
        for change, rtype, name, sku in rows:
            print(f"  {change:<10} {rtype:<55} {name:<40} {sku}")
    for note in report.notes:
        print(f"note: {note}")
    if report.passed:
        print(
            f"PREFLIGHT PASSED. Worst-case credit draw ${total:.2f}. Nothing was created."
        )
        return 0
    print(
        "PREFLIGHT REFUSED. Nothing was created. Fix every item and re-run:",
        file=sys.stderr,
    )
    for refusal in report.refusals:
        print(f"  - {refusal}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
