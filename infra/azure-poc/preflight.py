#!/usr/bin/env python3
"""Read-only preflight for the Azure PoC. Refuses unless every check passes.

It never creates, changes or deletes anything. It runs only ``az`` read commands and
``az deployment sub what-if`` (a preview). Usage, from the repository root::

    read -rs -p "PostgreSQL admin password: " PGPW; echo   # unexported shell variable
    STM_POC_PG_ADMIN_PASSWORD="$PGPW" python infra/azure-poc/preflight.py \\
        --subscription <subscription-id> \\
        --parameters infra/azure-poc/poc.parameters.json \\
        --deployment-name stm-poc-phase1-centralus-<suffix> \\
        --credit-remaining 200 --credit-expires 2026-12-31 \\
        --teardown-by 2026-12-29 \\
        --save-prices poc-prices.json \\
        --confirm-portal-checked

Phase 2 adds ``--phase 2 --image-tag <commit-sha>`` and uses the
``stm-poc-phase2-centralus-<suffix>`` deployment name.

Prices come from Microsoft's public Retail Prices API, fetched read-only on the operator's
machine (or from a saved API response with ``--prices-json``). Every line must match an
exact USD Consumption primary record in its declared meter region. A secondary regional
meter is accepted only when the plan explicitly declares its exact canonical primary and
both records share the meter ID and complete tier-price curve; otherwise it is refused.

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
import ipaddress
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "main.bicep"
COST_PLAN = HERE / "cost-plan.json"

ALLOWED_REGIONS = frozenset({"centralus"})
# Must match the PostgreSQL server literals in modules/poc.bicep.
POSTGRES_VERSION = "16"
POSTGRES_EDITION = "Burstable"
POSTGRES_SKU = "Standard_B1ms"
REQUIRED_PROVIDERS = (
    "Microsoft.App",
    "Microsoft.Consumption",  # the resource-group budget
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
# Phase 2 must create exactly these (type, name) pairs and nothing else; all existing
# Phase 1 infrastructure must preview as NoChange or Ignore.
APP_RESOURCE_TYPES = frozenset({"microsoft.app/containerapps", "microsoft.app/jobs"})
PHASE2_CREATES = frozenset(
    {
        ("microsoft.app/containerapps", "stm-api"),
        ("microsoft.app/jobs", "stm-db-bootstrap"),
        ("microsoft.app/jobs", "stm-db-migrate"),
    }
)
# Key Vault secret names the Phase 2 app and jobs reference (only names are ever read).
REQUIRED_SECRETS = (
    "app-password",
    "auth-csrf-key",
    "auth-mfa-key",
    "auth-rate-limit-key",
    "database-url",
    "db-admin-url",
    "migration-database-url",
    "migrator-password",
)
IMAGE_REPOSITORY = "stm-api"
PASSWORD_ENV = "STM_POC_PG_ADMIN_PASSWORD"
# Metadata only: name and the current version's enabled/expiry state. Never the value.
SECRET_METADATA_QUERY = (
    "[].{name:name, enabled:attributes.enabled, expires:attributes.expires}"
)
IMAGE_TAG_PATTERN = re.compile(r"[0-9a-f]{7,40}")
# Location rules for Create entries: every other reviewed type must be in the region.
GLOBAL_TYPES = frozenset(
    {
        "microsoft.network/privatednszones",
        "microsoft.network/privatednszones/virtualnetworklinks",
    }
)
LOCATIONLESS_TYPES = frozenset(
    {
        "microsoft.authorization/roleassignments",
        "microsoft.consumption/budgets",
        "microsoft.dbforpostgresql/flexibleservers/databases",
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
# Microsoft's public, unauthenticated price list. The preflight only reads it.
RETAIL_PRICES_URL = "https://prices.azure.com/api/retail/prices"
RETAIL_PRICES_HOST = "prices.azure.com"
RETAIL_PRICES_PATH = "/api/retail/prices"
MAX_PRICE_PAGES = 50
FREE_TRIAL_QUOTA_PREFIX = "FreeTrial"
# Failures of an az call: non-zero exit (RuntimeError), az missing (OSError), bad JSON.
AZ_ERRORS = (RuntimeError, OSError, ValueError)

Runner = Callable[[Sequence[str]], str]


def _child_env() -> dict[str, str]:
    """This process's environment minus the admin password: az never needs it there."""
    return {k: v for k, v in os.environ.items() if k != PASSWORD_ENV}


def az(args: Sequence[str]) -> str:
    """Run a read-only az command and return stdout. Raises on a non-zero exit."""
    result = subprocess.run(
        ["az", *args],
        capture_output=True,
        text=True,
        check=False,
        env=_child_env(),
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

    ``prices`` maps line id to a unit price from the Retail Prices API. Without it, the
    planning prices are used. That's for documentation only; the preflight always passes
    API prices.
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


Fetcher = Callable[[str], dict]


def is_retail_prices_url(url: str) -> bool:
    """True only for https://prices.azure.com[:443]/api/retail/prices[?query].

    Checks the parsed URL, not a string prefix, so lookalike hosts
    (``prices.azure.com.evil.example``), userinfo tricks, other ports, plain http and
    other paths are all rejected. The API's own next-page links carry ``:443``.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname == RETAIL_PRICES_HOST
        and port in (None, 443)
        and parts.username is None
        and parts.password is None
        and parts.path == RETAIL_PRICES_PATH
        and not parts.fragment
    )


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """The Retail Prices API doesn't redirect; following one could leave Microsoft."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "redirect refused: prices are read only from the API",
            headers,
            fp,
        )


_OPENER = urllib.request.build_opener(_RefuseRedirects())


def http_fetch(url: str) -> dict:
    """GET one page of the Retail Prices API (read-only, no credentials, no redirects)."""
    if not is_retail_prices_url(url):
        raise ValueError(
            "refusing to fetch prices from anywhere but the Retail Prices API"
        )
    with _OPENER.open(url, timeout=30) as response:
        if not is_retail_prices_url(response.geturl()):
            raise ValueError("price response came from outside the Retail Prices API")
        return json.loads(response.read().decode("utf-8"))


def fetch_price_records(fetch: Fetcher, plan: dict) -> list[dict]:
    """Fetch services in every meter region the plan explicitly relies on."""
    scopes = set()
    for line in plan["lines"]:
        meter = line["meter"]
        scopes.add((meter["serviceName"], line.get("meter_region", plan["region"])))
        primary = line.get("primary_meter")
        if primary:
            scopes.add((primary["serviceName"], primary["armRegionName"]))
    records = []
    for service, region in sorted(scopes):
        query = urllib.parse.urlencode(
            {
                "currencyCode": "USD",
                "$filter": (
                    f"serviceName eq '{service}' and armRegionName eq '{region}' "
                    "and priceType eq 'Consumption'"
                ),
            }
        )
        url: str | None = f"{RETAIL_PRICES_URL}?{query}"
        pages = 0
        while url:
            pages += 1
            if pages > MAX_PRICE_PAGES:
                raise ValueError(f"too many price pages for {service} in {region!r}")
            if not is_retail_prices_url(url):
                raise ValueError("price page link points outside the Retail Prices API")
            page = fetch(url)
            items = page.get("Items")
            if not isinstance(items, list):
                raise TypeError("price page has no Items list")
            records.extend(items)
            url = page.get("NextPageLink")
    return records


def _record_problems(record, meter, region, today, *, require_primary=True):
    problems = []
    if record.get("currencyCode") != "USD":
        problems.append(f"currencyCode {record.get('currencyCode')!r}, not 'USD'")
    if record.get("armRegionName") != region:
        problems.append(
            f"armRegionName {record.get('armRegionName')!r}, not {region!r}"
        )
    if record.get("type") != "Consumption":
        problems.append(
            f"type {record.get('type')!r}, not 'Consumption' (pay-as-you-go)"
        )
    if record.get("unitOfMeasure") != meter["unitOfMeasure"]:
        problems.append(
            f"unitOfMeasure {record.get('unitOfMeasure')!r}, not {meter['unitOfMeasure']!r}"
        )
    flag = record.get("isPrimaryMeterRegion")
    if require_primary and flag is not True:
        problems.append("not the primary meter region")
    elif not require_primary and flag is not False:
        problems.append("not marked as an explicitly secondary meter region")

    for field_name, label in (
        ("retailPrice", "retailPrice"),
        ("tierMinimumUnits", "tierMinimumUnits"),
    ):
        value = record.get(field_name)
        valid = not isinstance(value, bool) and isinstance(value, (int, float))
        try:
            valid = valid and math.isfinite(float(value)) and value >= 0
        except (OverflowError, TypeError, ValueError):
            valid = False
        if not valid:
            if label == "retailPrice":
                problems.append(
                    "retailPrice is not a non-negative number (or is non-finite)"
                )
            else:
                problems.append("tierMinimumUnits is not a finite non-negative number")
    try:
        effective = dt.date.fromisoformat(str(record.get("effectiveStartDate"))[:10])
    except ValueError:
        effective = None
    if effective is None or effective > today:
        problems.append("effectiveStartDate missing or in the future")
    if not record.get("meterId"):
        problems.append("no meterId")
    return problems


def _identity(record):
    return tuple(
        record.get(k) for k in ("serviceName", "productName", "skuName", "meterName")
    )


def _tier_curve(rows):
    return sorted(
        (float(row["tierMinimumUnits"]), float(row["retailPrice"])) for row in rows
    )


def prices_from_records(plan, records, today, report):
    """Price only exact primary records or explicitly linked secondary/primary pairs."""
    if not records:
        report.refuse("No Retail Prices records. Can't price the plan; refusing.")
        return None, []
    prices, evidence = {}, []

    def exact(meter, region):
        wanted = (
            meter["serviceName"],
            meter["productName"],
            meter["skuName"],
            meter["meterName"],
        )
        return [
            r
            for r in records
            if isinstance(r, dict)
            and _identity(r) == wanted
            and r.get("currencyCode") == "USD"
            and r.get("type") == "Consumption"
            and r.get("armRegionName") == region
        ]

    for line in plan["lines"]:
        meter = line["meter"]
        region = line.get("meter_region", plan["region"])
        regional = exact(meter, region)
        if not regional:
            near = sorted(
                {
                    f"{r.get('productName')} / {r.get('skuName')} / {r.get('meterName')} [{r.get('unitOfMeasure')}]"
                    for r in records
                    if isinstance(r, dict)
                    and r.get("serviceName") == meter["serviceName"]
                }
            )[:8]
            report.refuse(
                f"No exact USD pay-as-you-go {region or 'Global'} price record for "
                f"'{line['id']}' ({meter['productName']} / {meter['skuName']} / "
                f"{meter['meterName']}). Fix the meter identity in a reviewed commit. "
                f"Candidates: {'; '.join(near) or 'none'}."
            )
            continue

        primary = line.get("primary_meter")
        if primary:
            target_problems = sorted(
                {
                    p
                    for r in regional
                    for p in _record_problems(
                        r, meter, region, today, require_primary=False
                    )
                }
            )
            primary_region = primary["armRegionName"]
            canonical = exact(primary, primary_region)
            if not canonical:
                report.refuse(
                    f"Declared primary meter for '{line['id']}' has no exact "
                    f"USD pay-as-you-go {primary_region or 'Global'} record."
                )
                continue
            primary_problems = sorted(
                {
                    p
                    for r in canonical
                    for p in _record_problems(
                        r, primary, primary_region, today, require_primary=True
                    )
                }
            )
            if target_problems or primary_problems:
                report.refuse(
                    f"Price records for '{line['id']}' rejected: "
                    f"{'; '.join(target_problems + primary_problems)}."
                )
                continue
            target_ids = {r["meterId"] for r in regional}
            primary_ids = {r["meterId"] for r in canonical}
            declared_id = primary.get("meterId")
            if (
                not declared_id
                or target_ids != {declared_id}
                or primary_ids != {declared_id}
            ):
                report.refuse(
                    f"Declared primary meter for '{line['id']}' does not match the "
                    "explicit meterId shared by both records."
                )
                continue
            if _tier_curve(regional) != _tier_curve(canonical):
                report.refuse(
                    f"Declared primary meter for '{line['id']}' has a different full tier-price curve."
                )
                continue
            rows, priced_region = canonical, primary_region
        else:
            problems = sorted(
                {
                    p
                    for r in regional
                    for p in _record_problems(
                        r, meter, region, today, require_primary=True
                    )
                }
            )
            if problems:
                report.refuse(
                    f"Price record for '{line['id']}' rejected: {'; '.join(problems)}."
                )
                continue
            ids = {r["meterId"] for r in regional}
            if len(ids) != 1:
                report.refuse(
                    f"Ambiguous price for '{line['id']}': {len(ids)} different meters."
                )
                continue
            rows, priced_region = regional, region

        top = max(rows, key=lambda r: r["retailPrice"])
        units = meter.get("units_per_measure")
        try:
            valid_units = (
                not isinstance(units, bool)
                and isinstance(units, (int, float))
                and math.isfinite(float(units))
                and units > 0
            )
        except (OverflowError, TypeError, ValueError):
            valid_units = False
        if not valid_units:
            report.refuse(
                f"Plan line '{line['id']}' has invalid units_per_measure; refusing."
            )
            continue
        price = float(top["retailPrice"]) / float(units)
        if not math.isfinite(price) or price <= 0:
            report.refuse(
                f"Price for '{line['id']}' is zero in every tier; can't bound cost."
            )
            continue
        prices[line["id"]] = price
        evidence.append(
            f"{line['id']}: "
            + "$"
            + f"{top['retailPrice']} per {top['unitOfMeasure']} "
            f"(primary region {priced_region or 'Global'}, meterId {top['meterId']}, "
            f"effective {str(top['effectiveStartDate'])[:10]})"
        )
    if len(prices) != len(plan["lines"]):
        return None, evidence
    return prices, evidence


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


def check_postgres_capability(
    run: Runner, subscription: str, region: str, report: Report
) -> None:
    """Refuse unless this subscription may create the planned server in the region.

    what-if does not check regional offer restrictions; a free trial can be blocked from
    PostgreSQL Flexible Server in a region even though the preview succeeds.
    """
    try:
        raw = run(
            [
                "postgres",
                "flexible-server",
                "list-skus",
                "--location",
                region,
                "--subscription",
                subscription,
                "-o",
                "json",
            ]
        )
        capabilities = json.loads(raw)
    except AZ_ERRORS:
        report.refuse(
            f"Can't read PostgreSQL Flexible Server capabilities for {region}; refusing."
        )
        return
    if not isinstance(capabilities, list) or not capabilities:
        report.refuse(
            f"No PostgreSQL Flexible Server capabilities returned for {region}."
        )
        return
    versions, skus, reasons, top_reasons = set(), set(), [], []
    for capability in capabilities:
        if not isinstance(capability, dict):
            continue
        reason = capability.get("reason")
        if reason:
            top_reasons.append(str(reason))
        # A version, edition or SKU counts as offered only if its own entry carries no
        # restriction reason; a non-empty nested reason is a restriction too.
        for version in capability.get("supportedServerVersions") or []:
            if isinstance(version, dict) and isinstance(version.get("name"), str):
                if version.get("reason"):
                    reasons.append(f"version {version['name']}: {version['reason']}")
                else:
                    versions.add(version["name"])
        for edition in capability.get("supportedServerEditions") or []:
            if not isinstance(edition, dict) or edition.get("name") != POSTGRES_EDITION:
                continue
            if edition.get("reason"):
                reasons.append(f"{POSTGRES_EDITION} edition: {edition['reason']}")
                continue
            for sku in edition.get("supportedServerSkus") or []:
                if isinstance(sku, dict) and isinstance(sku.get("name"), str):
                    if sku.get("reason"):
                        reasons.append(f"SKU {sku['name']}: {sku['reason']}")
                    else:
                        skus.add(sku["name"])
    if top_reasons:
        report.refuse(
            f"PostgreSQL Flexible Server is restricted for this subscription in {region}: "
            f"{top_reasons[0]}"
        )
        return
    wanted = (
        f"version {POSTGRES_VERSION}:",
        f"{POSTGRES_EDITION} edition:",
        f"SKU {POSTGRES_SKU}:",
    )
    for reason in reasons:
        if reason.startswith(wanted):
            report.refuse(
                f"PostgreSQL {reason.split(':', 1)[0]} is restricted for this subscription "
                f"in {region}: {reason.split(':', 1)[1].strip()}"
            )
            return
    if POSTGRES_VERSION not in versions:
        report.refuse(
            f"PostgreSQL version {POSTGRES_VERSION} is not offered to this subscription "
            f"in {region}."
        )
    if POSTGRES_SKU not in skus:
        report.refuse(
            f"PostgreSQL {POSTGRES_EDITION} {POSTGRES_SKU} is not offered to this "
            f"subscription in {region}."
        )


def expected_deployment_name(phase: int, region: str, suffix: object) -> str | None:
    """Unique per phase, region and suffix: never reuse a subscription deployment name."""
    if not isinstance(suffix, str) or not re.fullmatch(r"[a-z0-9]{3,8}", suffix):
        return None
    return f"stm-poc-phase{phase}-{region}-{suffix}"


def check_deployment_name(
    run: Runner,
    subscription: str,
    name: object,
    phase: int,
    region: str,
    suffix: object,
    report: Report,
) -> None:
    """Refuse unless the name is this phase's unique name and isn't already used.

    A subscription deployment name that already exists (for example the failed East US 2
    ``stm-poc-phase1``) can't be redeployed in another location, and reusing one hides
    which run produced which resources.
    """
    expected = expected_deployment_name(phase, region, suffix)
    if expected is None:
        report.refuse("Can't derive the deployment name without a valid suffix.")
        return
    if name != expected:
        report.refuse(
            f"Deployment name must be {expected!r} for phase {phase} (got {name!r})."
        )
        return
    try:
        existing = json.loads(
            run(
                [
                    "deployment",
                    "sub",
                    "list",
                    "--subscription",
                    subscription,
                    "--query",
                    f"[?name=='{expected}'].{{name:name,location:location}}",
                    "-o",
                    "json",
                ]
            )
        )
    except AZ_ERRORS:
        report.refuse(
            "Can't list subscription deployments to check the name; refusing."
        )
        return
    if not isinstance(existing, list):
        report.refuse("Unexpected deployment list output; refusing.")
    elif existing:
        location = (
            existing[0].get("location") if isinstance(existing[0], dict) else None
        )
        report.refuse(
            f"Deployment name {expected!r} is already used in this subscription "
            f"(location {location!r}). Never reuse a deployment name; stop and review."
        )


def check_phase2_inputs(
    run: Runner,
    subscription: str,
    suffix: object,
    image_tag: object,
    git_head: object,
    git_dirty: bool,
    report: Report,
    today: dt.date,
) -> None:
    """Phase 2 only: the image is from this reviewed commit, and its secrets exist."""
    if not isinstance(image_tag, str) or not IMAGE_TAG_PATTERN.fullmatch(image_tag):
        report.refuse("Phase 2 needs --image-tag: the reviewed commit SHA (7-40 hex).")
        return
    if not isinstance(git_head, str) or not re.fullmatch(r"[0-9a-f]{40}", git_head):
        report.refuse("Can't read this checkout's commit; refusing.")
    elif not git_head.startswith(image_tag):
        report.refuse(
            f"Image tag {image_tag} is not this checkout's commit {git_head[:12]}; "
            "build and preview from the same reviewed commit."
        )
    if git_dirty:
        report.refuse(
            "This checkout has uncommitted changes, or untracked files under backend/ "
            "that could enter the image; refusing."
        )
    if not isinstance(suffix, str) or not re.fullmatch(r"[a-z0-9]{3,8}", suffix):
        return
    try:
        tags = json.loads(
            run(
                [
                    "acr",
                    "repository",
                    "show-tags",
                    "--name",
                    f"stmpoc{suffix}acr",
                    "--repository",
                    IMAGE_REPOSITORY,
                    "--subscription",
                    subscription,
                    "-o",
                    "json",
                ]
            )
        )
    except AZ_ERRORS:
        tags = None
    if not isinstance(tags, list) or image_tag not in tags:
        report.refuse(
            f"Image {IMAGE_REPOSITORY}:{image_tag} isn't in registry stmpoc{suffix}acr; "
            "build it first (runbook step 5)."
        )
    try:
        names = json.loads(
            run(
                [
                    "keyvault",
                    "secret",
                    "list",
                    "--vault-name",
                    f"stmpoc{suffix}kv",
                    "--subscription",
                    subscription,
                    "--query",
                    SECRET_METADATA_QUERY,
                    "-o",
                    "json",
                ]
            )
        )
    except AZ_ERRORS:
        names = None
    if not isinstance(names, list):
        report.refuse(f"Can't list secret metadata in stmpoc{suffix}kv; refusing.")
        return
    usable, present = set(), set()
    for entry in names:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        present.add(entry["name"])
        expires = entry.get("expires")
        expired = False
        if expires is not None:
            try:
                when = dt.datetime.fromisoformat(
                    str(expires)
                )  # Python 3.11+ accepts "Z"
                expired = when.date() <= today
            except ValueError:
                expired = True
        if entry.get("enabled") is True and not expired:
            usable.add(entry["name"])
    missing = [n for n in REQUIRED_SECRETS if n not in present]
    unusable = [n for n in REQUIRED_SECRETS if n in present and n not in usable]
    if missing:
        report.refuse(
            f"Key Vault stmpoc{suffix}kv is missing secret(s): {', '.join(missing)} "
            "(runbook step 4)."
        )
    if unusable:
        report.refuse(
            f"Key Vault stmpoc{suffix}kv secret(s) not enabled or expired: "
            f"{', '.join(unusable)}."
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
    try:
        valid_remaining = (
            not isinstance(remaining, bool)
            and isinstance(remaining, (int, float))
            and math.isfinite(float(remaining))
            and remaining > 0
        )
    except (OverflowError, TypeError, ValueError):
        valid_remaining = False
    if not valid_remaining:
        report.refuse(
            "Remaining credit must be a finite positive amount read from the portal today."
        )
        return None

    raw_fraction = plan.get("max_credit_fraction")
    try:
        valid_fraction = (
            not isinstance(raw_fraction, bool)
            and isinstance(raw_fraction, (int, float))
            and math.isfinite(float(raw_fraction))
        )
        fraction = float(raw_fraction) if valid_fraction else math.nan
        valid_fraction = valid_fraction and 0 < fraction <= 1
    except (OverflowError, TypeError, ValueError):
        valid_fraction = False
        fraction = math.nan
    if not valid_fraction:
        report.refuse(
            "Cost plan max_credit_fraction must be finite, greater than 0, and at most 1."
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
            "Can't compute the worst case without a matching price record for every line."
        )
        return None
    days = (teardown_by - today).days + 1
    total, _ = worst_case_cost(plan, days, prices)
    if not math.isfinite(total) or total < 0:
        report.refuse("Worst-case cost is not a finite non-negative amount; refusing.")
        return None
    ceiling = round(float(remaining) * fraction, 2)
    if total > ceiling:
        report.refuse(
            f"Worst-case cost ${total:.2f} for {days} days exceeds the safety ceiling "
            f"${ceiling:.2f} ({int(fraction * 100)}% of remaining credit)."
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


def check_what_if(what_if, report, subscription, suffix, *, phase=1, region=None):
    """Require a successful preview in the exact expected subscription/resource group.

    Phase 1 must not create the app or jobs. Phase 2 must create exactly
    ``PHASE2_CREATES`` and leave everything else NoChange or Ignore.
    """
    if not isinstance(what_if, dict) or what_if.get("status") != "Succeeded":
        status = what_if.get("status") if isinstance(what_if, dict) else None
        report.refuse(
            f"what-if did not succeed with an explicit Succeeded status (status {status})."
        )
    changes = what_if.get("changes") if isinstance(what_if, dict) else None
    if not isinstance(changes, list) or not changes:
        report.refuse("what-if returned no changes; can't confirm the plan.")
        return []
    group = f"stm-poc-{suffix}-rg" if isinstance(suffix, str) else ""
    scope = (
        f"/subscriptions/{subscription}/resourceGroups/{group}".casefold()
        if isinstance(subscription, str) and subscription and group
        else ""
    )
    rows = []
    creates = set()
    for change in changes:
        if not isinstance(change, dict):
            report.refuse("what-if returned a malformed change entry.")
            continue
        change_type = change.get("changeType")
        resource_type = _change_type(change)
        resource_id = change.get("resourceId") or ""
        name = resource_id.rsplit("/", 1)[-1] if isinstance(resource_id, str) else ""
        sku = _change_sku(change)
        rows.append((str(change_type), resource_type, name, sku or "-"))
        if change_type == "Create":
            creates.add((resource_type, name))
            after = change.get("after") if isinstance(change.get("after"), dict) else {}
            location = after.get("location")
            wanted = (
                "global"
                if resource_type in GLOBAL_TYPES
                else None
                if resource_type in LOCATIONLESS_TYPES
                else region
            )
            if wanted and (
                not isinstance(location, str) or location.casefold() != wanted
            ):
                report.refuse(
                    f"what-if would create {name or resource_type} with location "
                    f"{location!r}, not {wanted!r}."
                )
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
        rid = resource_id.casefold() if isinstance(resource_id, str) else ""
        if not scope or not rid or not (rid == scope or rid.startswith(scope + "/")):
            report.refuse(
                "Change outside the exact expected subscription and PoC resource group: "
                f"{resource_id or 'unknown'}."
            )
    if phase == 2:
        unexpected = sorted(creates - PHASE2_CREATES)
        missing = sorted(PHASE2_CREATES - creates)
        if unexpected:
            report.refuse(
                "Phase 2 may create only the API app and the two jobs; it would also create: "
                + ", ".join(f"{t} {n}" for t, n in unexpected)
            )
        if missing:
            report.refuse(
                "Phase 2 what-if doesn't create: "
                + ", ".join(f"{t} {n}" for t, n in missing)
            )
    else:
        apps = sorted((t, n) for t, n in creates if t in APP_RESOURCE_TYPES)
        if apps:
            report.refuse(
                "Phase 1 must not create apps or jobs: " + ", ".join(n for _, n in apps)
            )
    return rows


def run_what_if(
    run: Runner,
    subscription: str,
    region: str,
    parameters: Path,
    password: str,
    *,
    phase: int = 1,
    image_tag: str | None = None,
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
                "--parameters",
                *(
                    ["deployApps=true", f"imageTag={image_tag}"]
                    if phase == 2
                    else ["deployApps=false"]
                ),
                "--no-pretty-print",
                "-o",
                "json",
            ]
        )
    return json.loads(output)


def _parameter_values(parameters):
    return {
        key: (value or {}).get("value")
        for key, value in (parameters.get("parameters") or {}).items()
    }


def check_parameters(parameters, region, report):
    values = _parameter_values(parameters)
    cidrs = values.get("allowedIngressCidrs")
    if not isinstance(cidrs, list) or not cidrs:
        report.refuse("allowedIngressCidrs must list the operator's IP ranges.")
        cidrs = []
    for cidr in cidrs:
        if not isinstance(cidr, str) or "/" not in cidr:
            report.refuse(
                "allowedIngressCidrs entries must be CIDR ranges like 203.0.113.7/32."
            )
            continue
        try:
            network = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            report.refuse(f"Ingress range {cidr!r} is not a valid IPv4 CIDR.")
            continue
        if not isinstance(network, ipaddress.IPv4Network):
            report.refuse(
                f"Ingress range {cidr!r} must be a single public IPv4 host (/32)."
            )
        elif network.prefixlen != 32:
            report.refuse(
                f"Ingress range {cidr} is far too broad; use a single public IPv4 host (/32)."
            )
        elif not network.network_address.is_global:
            report.refuse(
                f"Ingress range {cidr} is not a globally routable public IPv4 address."
            )

    if "postgresAdminPassword" in values:
        report.refuse("The parameters file must not contain postgresAdminPassword.")
    if values.get("location", region) != region:
        report.refuse("Parameter 'location' doesn't match --region.")
    suffix = values.get("suffix")
    if not isinstance(suffix, str) or not re.fullmatch(r"[a-z0-9]{3,8}", suffix):
        report.refuse("Parameter 'suffix' must be 3-8 lowercase letters or digits.")
    principal = values.get("operatorPrincipalId")
    try:
        parsed = uuid.UUID(principal) if isinstance(principal, str) else None
    except (ValueError, AttributeError):
        parsed = None
    if parsed is None or parsed.int == 0 or str(parsed) != principal.lower():
        report.refuse("operatorPrincipalId must be a valid non-zero UUID.")

    emails = values.get("budgetContactEmails")
    if not isinstance(emails, list) or not emails:
        report.refuse("budgetContactEmails must name at least one non-example address.")
        return
    for email in emails:
        if not isinstance(email, str):
            report.refuse(
                "budgetContactEmails must contain valid non-example addresses."
            )
            continue
        parts = email.split("@")
        if (
            len(parts) != 2
            or not parts[0]
            or not parts[1]
            or any(character.isspace() for character in email)
            or "." not in parts[1]
            or parts[1].startswith(".")
            or parts[1].endswith(".")
        ):
            report.refuse(
                "budgetContactEmails must contain valid non-example addresses."
            )
            continue
        domain = parts[1].lower()
        if (
            domain == "example"
            or domain.startswith("example.")
            or domain.endswith((".example", ".test", ".invalid"))
        ):
            report.refuse("budgetContactEmails must use a real non-example address.")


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
    price_records: list[dict] | None,
    plan: dict | None = None,
    phase: int = 1,
    deployment_name: str | None = None,
    image_tag: str | None = None,
    git_head: str | None = None,
    git_dirty: bool = True,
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
    check_postgres_capability(run, subscription, region, report)
    suffix = _parameter_values(parameters).get("suffix")
    if phase not in (1, 2):
        report.refuse("Phase must be 1 or 2.")
    check_deployment_name(
        run, subscription, deployment_name, phase, region, suffix, report
    )
    if phase == 2:
        check_phase2_inputs(
            run, subscription, suffix, image_tag, git_head, git_dirty, report, today
        )
    prices, evidence = prices_from_records(plan, price_records, today, report)
    report.notes.extend(f"price {line}" for line in evidence)
    total = check_credit(plan, prices, remaining, expires, teardown_by, today, report)
    rows: list[tuple[str, str, str, str]] = []
    if what_if is None:
        report.refuse("No what-if result to check.")
    else:
        rows = check_what_if(
            what_if, report, subscription, suffix, phase=phase, region=region
        )
    return report, rows, total


_SUBSCRIPTION_IN_ID = re.compile(r"(/subscriptions/)[0-9a-fA-F-]{36}", re.IGNORECASE)


def redact(text: str) -> str:
    """Blank subscription IDs in printed resource IDs (they're kept out of chats and logs)."""
    return _SUBSCRIPTION_IN_ID.sub(r"\1<subscription>", text)


def git_state(repo: Path = HERE) -> tuple[str | None, bool]:
    """(HEAD commit, dirty?) of this checkout; (None, True) if unreadable.

    Dirty means a modified tracked file anywhere, or any untracked file under backend/
    (the image build context), so the image can't silently differ from HEAD. The
    runbook also builds from ``git archive HEAD backend``, which holds tracked files only.
    """

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            check=True,
            env=_child_env(),
        ).stdout.strip()

    try:
        head = git("rev-parse", "HEAD")
        root = git("rev-parse", "--show-toplevel")
        tracked = git("-C", root, "status", "--porcelain", "--untracked-files=no")
        untracked = git(
            "-C", root, "ls-files", "--others", "--exclude-standard", "--", "backend"
        )
    except (OSError, subprocess.CalledProcessError):
        return None, True
    return head, bool(tracked or untracked)


def _date(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def main(
    argv: Sequence[str] | None = None, run: Runner = az, fetch: Fetcher = http_fetch
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--subscription", required=True)
    parser.add_argument("--region", default="centralus")
    parser.add_argument("--parameters", required=True, type=Path)
    parser.add_argument("--credit-remaining", required=True, type=float)
    parser.add_argument("--credit-expires", required=True, type=_date)
    parser.add_argument("--teardown-by", required=True, type=_date)
    parser.add_argument("--confirm-portal-checked", action="store_true")
    parser.add_argument("--phase", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--deployment-name",
        required=True,
        help="The unique name the create step will use: stm-poc-phase<N>-<region>-<suffix>.",
    )
    parser.add_argument(
        "--image-tag",
        help="Phase 2: the reviewed commit SHA the image was built from (step 5).",
    )
    parser.add_argument(
        "--prices-json",
        type=Path,
        help="Use a saved Retail Prices API response ({'Items': [...]}) instead of fetching.",
    )
    parser.add_argument(
        "--save-prices",
        type=Path,
        help="Write the fetched Retail Prices records here, for the PoC log.",
    )
    parser.add_argument(
        "--what-if-json",
        type=Path,
        help="Use a saved `az deployment sub what-if --no-pretty-print -o json` result.",
    )
    args = parser.parse_args(argv)

    parameters = json.loads(args.parameters.read_text())
    price_records: list[dict] | None
    try:
        if args.prices_json:
            saved = json.loads(args.prices_json.read_text())
            price_records = saved.get("Items") if isinstance(saved, dict) else None
        else:
            price_records = fetch_price_records(fetch, load_plan())
            if args.save_prices:
                args.save_prices.write_text(
                    json.dumps({"Items": price_records}, indent=2)
                )
    except (OSError, ValueError, TypeError) as exc:  # network, bad JSON, wrong shape
        print(f"Couldn't read Retail Prices records: {exc}", file=sys.stderr)
        price_records = None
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
                run,
                args.subscription,
                args.region,
                args.parameters,
                password,
                phase=args.phase,
                image_tag=args.image_tag,
            )
        except AZ_ERRORS:
            print(
                "what-if failed. Run `az deployment sub what-if` yourself to see Azure's error.",
                file=sys.stderr,
            )
            what_if = None

    head, dirty = git_state()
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
        price_records=price_records,
        phase=args.phase,
        deployment_name=args.deployment_name,
        image_tag=args.image_tag,
        git_head=head,
        git_dirty=dirty,
    )

    if rows:
        print("Planned changes (from what-if):")
        for change, rtype, name, sku in rows:
            print(f"  {change:<10} {rtype:<55} {name:<40} {sku}")
    for note in report.notes:
        print(f"note: {redact(note)}")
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
        print(f"  - {redact(refusal)}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
