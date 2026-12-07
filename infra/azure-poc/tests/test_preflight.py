"""Preflight refuses on anything uncertain and passes only a fully confirmed plan."""

import copy
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preflight as pf

SUB = "00000000-0000-0000-0000-000000000001"
RG = f"/subscriptions/{SUB}/resourceGroups/stm-poc-abc123-rg"
TODAY = dt.date(2026, 12, 3)
EXPIRES = dt.date(2026, 12, 31)
TEARDOWN = dt.date(2026, 12, 29)
HEAD = "0123456789abcdef0123456789abcdef01234567"
PARAMS = {
    "parameters": {
        "suffix": {"value": "abc123"},
        "allowedIngressCidrs": {"value": ["8.8.8.8/32"]},
        "operatorPrincipalId": {"value": "11111111-1111-1111-1111-111111111111"},
        "budgetContactEmails": {"value": ["billing@towcompany.com"]},
        "budgetStartDate": {"value": "2026-12-01"},
    }
}


_NO_LOCATION = {
    "microsoft.authorization/roleassignments",
    "microsoft.consumption/budgets",
    "microsoft.dbforpostgresql/flexibleservers/databases",
}
_GLOBAL = {
    "microsoft.network/privatednszones",
    "microsoft.network/privatednszones/virtualnetworklinks",
}


def _change(rtype, name, sku=None, change="Create", rid=None, props_sku=None):
    after = {"type": rtype, "name": name}
    if rtype.lower() not in _NO_LOCATION:
        after["location"] = "global" if rtype.lower() in _GLOBAL else "centralus"
    if sku:
        after["sku"] = {"name": sku}
    if props_sku:  # Key Vault and Log Analytics keep their SKU under properties
        after["properties"] = {"sku": {"name": props_sku}}
    return {
        "changeType": change,
        "resourceId": rid or f"{RG}/providers/{rtype}/{name}",
        "after": after,
    }


PLAN = pf.load_plan()


# TEST-ONLY SYNTHETIC DATA. These records are built from the plan's own meter identities
# and *planning* prices to exercise the matching logic. They are not real Azure prices and
# must never be saved or used as price evidence; the preflight fetches real records.


def _record(line, **changes):
    """A synthetic, test-only Retail Prices record matching one line meter."""
    meter = line["meter"]
    primary = line.get("primary_meter")
    record = {
        "currencyCode": "USD",
        "armRegionName": line.get("meter_region", "centralus"),
        "type": "Consumption",
        "isPrimaryMeterRegion": primary is None,
        "serviceName": meter["serviceName"],
        "productName": meter["productName"],
        "skuName": meter["skuName"],
        "meterName": meter["meterName"],
        "unitOfMeasure": meter["unitOfMeasure"],
        "retailPrice": line["planning_price"],
        "tierMinimumUnits": 0,
        "effectiveStartDate": "2026-01-01T00:00:00Z",
        "meterId": (
            primary["meterId"]
            if primary
            else f"meter-{meter['serviceName']}-{meter['meterName']}"
        ),
    }
    record.update(changes)
    return record


def _primary_meter_record(line, **changes):
    """Synthetic canonical primary record for a declared exact meter alias."""
    primary = line["primary_meter"]
    record = {
        "currencyCode": "USD",
        "armRegionName": primary["armRegionName"],
        "type": "Consumption",
        "isPrimaryMeterRegion": True,
        "serviceName": primary["serviceName"],
        "productName": primary["productName"],
        "skuName": primary["skuName"],
        "meterName": primary["meterName"],
        "unitOfMeasure": primary["unitOfMeasure"],
        "retailPrice": line["planning_price"],
        "tierMinimumUnits": 0,
        "effectiveStartDate": "2026-01-01T00:00:00Z",
        "meterId": primary["meterId"],
    }
    record.update(changes)
    return record


def _matches_meter(record, meter, region):
    return (
        all(
            record.get(k) == meter.get(k)
            for k in ("serviceName", "productName", "skuName", "meterName")
        )
        and record.get("armRegionName") == region
    )


def _plan_records():
    records = []
    for line in PLAN["lines"]:
        if line["id"] == "pitr-drill-server":
            continue
        records.append(_record(line))
        if line.get("primary_meter"):
            records.append(_primary_meter_record(line))
    return records


RECORDS = _plan_records()


def _records(line_id, **changes):
    """RECORDS with a line and its declared primary record replaced."""
    target = next(line for line in PLAN["lines"] if line["id"] == line_id)
    region = target.get("meter_region", "centralus")
    keep = [
        r
        for r in RECORDS
        if not _matches_meter(r, target["meter"], region)
        and not (
            target.get("primary_meter")
            and _matches_meter(
                r,
                target["primary_meter"],
                target["primary_meter"]["armRegionName"],
            )
        )
    ]
    if changes.get("_remove"):
        return keep
    replacements = [_record(target, **changes)]
    if target.get("primary_meter"):
        replacements.append(_primary_meter_record(target))
    return [*keep, *replacements]


GOOD_WHAT_IF = {
    "status": "Succeeded",
    "changes": [
        _change("Microsoft.Resources/resourceGroups", "stm-poc-abc123-rg", rid=RG),
        _change(
            "Microsoft.DBforPostgreSQL/flexibleServers",
            "stm-poc-abc123-pg",
            "Standard_B1ms",
        ),
        _change("Microsoft.ContainerRegistry/registries", "stmpocabc123acr", "Basic"),
        _change("Microsoft.KeyVault/vaults", "stmpocabc123kv", props_sku="standard"),
        _change(
            "Microsoft.OperationalInsights/workspaces",
            "stm-poc-abc123-logs",
            props_sku="PerGB2018",
        ),
        _change("Microsoft.App/managedEnvironments", "stm-poc-abc123-env"),
        _change("Microsoft.Consumption/budgets", "stm-poc-abc123-budget"),
    ],
}


def _pg_capabilities(
    *, reason=None, versions=("15", "16", "17"), skus=("Standard_B1ms", "Standard_B2s")
):
    return [
        {
            "name": "FlexibleServerCapabilities",
            "reason": reason,
            "supportedServerVersions": [{"name": v} for v in versions],
            "supportedServerEditions": [
                {
                    "name": "Burstable",
                    "supportedServerSkus": [{"name": sku} for sku in skus],
                },
                {
                    "name": "GeneralPurpose",
                    "supportedServerSkus": [{"name": "Standard_D2ds_v5"}],
                },
            ],
        }
    ]


class FakeAz:
    def __init__(
        self,
        *,
        quota="FreeTrial_2014-09-01",
        limit="On",
        state="Enabled",
        providers=None,
        pg_capabilities=None,
        deployments=None,
        acr_tags=None,
        secrets=None,
    ):
        self.quota, self.limit, self.state = quota, limit, state
        self.providers = providers or {}
        self.pg_capabilities = (
            pg_capabilities if pg_capabilities is not None else _pg_capabilities()
        )
        self.deployments = deployments if deployments is not None else []
        self.acr_tags = acr_tags if acr_tags is not None else [HEAD[:12], "0" * 12]
        self.secrets = (
            secrets
            if secrets is not None
            else [
                {"name": n, "enabled": True, "expires": None}
                for n in pf.REQUIRED_SECRETS
            ]
        )
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["account", "show"]:
            return json.dumps({"id": SUB, "state": self.state})
        if args[0] == "rest":
            return json.dumps(
                {
                    "subscriptionPolicies": {
                        "quotaId": self.quota,
                        "spendingLimit": self.limit,
                    }
                }
            )
        if args[:2] == ["provider", "show"]:
            return self.providers.get(args[3], "Registered") + "\n"
        if args[:3] == ["deployment", "sub", "list"]:
            return json.dumps(self.deployments)
        if args[:3] == ["acr", "repository", "show-tags"]:
            if isinstance(self.acr_tags, Exception):
                raise self.acr_tags
            return json.dumps(self.acr_tags)
        if args[:3] == ["keyvault", "secret", "list"]:
            if isinstance(self.secrets, Exception):
                raise self.secrets
            return json.dumps(self.secrets)
        if args[:3] == ["postgres", "flexible-server", "list-skus"]:
            if isinstance(self.pg_capabilities, Exception):
                raise self.pg_capabilities
            return json.dumps(self.pg_capabilities)
        raise AssertionError(f"unexpected az call {args}")


def _run(fake=None, **overrides):
    kwargs = {
        "run": fake or FakeAz(),
        "subscription": SUB,
        "region": "centralus",
        "parameters": PARAMS,
        "remaining": 200.0,
        "expires": EXPIRES,
        "teardown_by": TEARDOWN,
        "today": TODAY,
        "portal_checked": True,
        "what_if": GOOD_WHAT_IF,
        "price_records": RECORDS,
        "deployment_name": "stm-poc-phase1-centralus-abc123",
        "git_head": HEAD,
        "git_dirty": False,
    }
    kwargs.update(overrides)
    return pf.preflight(**kwargs)


def test_a_confirmed_free_trial_plan_passes():
    report, rows, total = _run()
    assert report.passed, report.refusals
    assert total is not None and 0 < total <= 100
    assert (
        "Create",
        "microsoft.dbforpostgresql/flexibleservers",
        "stm-poc-abc123-pg",
        "Standard_B1ms",
    ) in rows


def test_preflight_makes_only_read_only_az_calls():
    fake = FakeAz()
    _run(fake)
    verbs = {tuple(call[:2]) for call in fake.calls}
    assert verbs <= {
        ("account", "show"),
        ("rest", "--method"),
        ("provider", "show"),
        ("postgres", "flexible-server"),
        ("deployment", "sub"),
        ("acr", "repository"),
        ("keyvault", "secret"),
    }
    assert all(call[2] == "get" for call in fake.calls if call[0] == "rest")
    assert all(call[2] == "list-skus" for call in fake.calls if call[0] == "postgres")
    assert all(call[2] == "list" for call in fake.calls if call[0] == "deployment")


def test_phase2_preflight_makes_only_read_only_az_calls():
    fake = FakeAz()
    report, _, _ = _run(fake, **PHASE2)
    assert report.passed, report.refusals
    reads = {
        tuple(c[:3]) for c in fake.calls if c[0] in ("acr", "keyvault", "deployment")
    }
    assert reads == {
        ("acr", "repository", "show-tags"),
        ("keyvault", "secret", "list"),
        ("deployment", "sub", "list"),
    }
    kv = next(c for c in fake.calls if c[0] == "keyvault")
    query = kv[kv.index("--query") + 1]
    assert query == pf.SECRET_METADATA_QUERY
    assert "value" not in query.lower()  # metadata only, never secret values


@pytest.mark.parametrize(
    "fake, expected",
    [
        (FakeAz(limit="Off"), "Spending limit is not On"),
        (FakeAz(limit="CurrentPeriodOff"), "Spending limit is not On"),
        (FakeAz(quota="PayAsYouGo_2014-09-01"), "not a free trial"),
        (FakeAz(state="Disabled"), "not Enabled"),
        (
            FakeAz(providers={"Microsoft.App": "NotRegistered"}),
            "Microsoft.App is 'NotRegistered'",
        ),
    ],
)
def test_subscription_problems_refuse(fake, expected):
    report, _, _ = _run(fake)
    assert not report.passed
    assert any(expected in r for r in report.refusals), report.refusals


def test_unreadable_subscription_refuses():
    def broken(args):
        raise RuntimeError("not signed in")

    report, _, _ = _run(broken)
    assert any("Can't read the subscription" in r for r in report.refusals)


def test_portal_confirmation_is_required():
    report, _, _ = _run(portal_checked=False)
    assert any("--confirm-portal-checked" in r for r in report.refusals)


@pytest.mark.parametrize(
    "overrides, expected",
    [
        (
            {"teardown_by": dt.date(2026, 12, 30)},
            "at least 2 days before the credit expires",
        ),
        ({"expires": dt.date(2026, 12, 2)}, "already expired"),
        ({"remaining": 0.0}, "positive amount"),
        ({"remaining": float("nan")}, "finite positive amount"),
        ({"remaining": float("inf")}, "finite positive amount"),
        ({"remaining": float("-inf")}, "finite positive amount"),
        ({"remaining": True}, "finite positive amount"),
        ({"remaining": 60.0}, "exceeds the safety ceiling"),
        ({"teardown_by": dt.date(2026, 12, 3)}, "must be in the future"),
    ],
)
def test_credit_and_dates_refuse(overrides, expected):
    report, _, _ = _run(**overrides)
    assert any(expected in r for r in report.refusals), report.refusals


@pytest.mark.parametrize(
    "fraction",
    [float("nan"), float("inf"), float("-inf"), -0.1, 0.0, 1.01, True],
)
def test_invalid_credit_safety_fraction_refuses(fraction):
    plan = copy.deepcopy(PLAN)
    plan["max_credit_fraction"] = fraction
    report, _, total = _run(plan=plan)
    assert not report.passed
    assert total is None
    assert any("max_credit_fraction" in refusal for refusal in report.refusals)


def test_non_finite_worst_case_cost_refuses():
    plan = copy.deepcopy(PLAN)
    plan["lines"][0]["quantity_per_day"] = float("nan")
    report, _, total = _run(plan=plan)
    assert not report.passed
    assert total is None
    assert any(
        "Worst-case cost is not a finite" in refusal for refusal in report.refusals
    )


@pytest.mark.parametrize(
    "change, expected",
    [
        (
            _change(
                "Microsoft.DBforPostgreSQL/flexibleServers", "pg", "Standard_D2ds_v5"
            ),
            "Unreviewed SKU",
        ),
        (
            _change("Microsoft.ContainerRegistry/registries", "acr", "Premium"),
            "Unreviewed SKU",
        ),
        (
            _change("Microsoft.KeyVault/vaults", "kv2", props_sku="premium"),
            "Unreviewed SKU",
        ),
        (
            _change(
                "Microsoft.OperationalInsights/workspaces",
                "logs2",
                props_sku="CapacityReservation",
            ),
            "Unreviewed SKU",
        ),
        (
            _change("Microsoft.KeyVault/vaults", "kv3"),
            "Unreviewed SKU for microsoft.keyvault/vaults: unknown",
        ),
        (
            _change("Microsoft.Compute/virtualMachines", "vm"),
            "Unreviewed resource type",
        ),
        (
            _change("Microsoft.SaaS/resources", "marketplace"),
            "Unreviewed resource type",
        ),
        (
            _change("Microsoft.KeyVault/vaults", "kv", change="Delete"),
            "only Create, NoChange",
        ),
        (
            _change("Microsoft.KeyVault/vaults", "kv", change="Modify"),
            "only Create, NoChange",
        ),
        (
            _change("Microsoft.KeyVault/vaults", "kv", change="Unsupported"),
            "only Create, NoChange",
        ),
        (
            _change("Microsoft.KeyVault/vaults", "kv", change="Deploy"),
            "only Create, NoChange",
        ),
        (
            _change(
                "Microsoft.KeyVault/vaults",
                "other",
                rid=f"/subscriptions/{SUB}/resourceGroups/prod-rg/providers/Microsoft.KeyVault/vaults/other",
            ),
            "outside the exact expected subscription and PoC resource group",
        ),
        (
            _change(
                "Microsoft.KeyVault/vaults",
                "other",
                rid=f"/subscriptions/{SUB}/resourceGroups/stm-poc-other-rg/providers/Microsoft.KeyVault/vaults/other",
            ),
            "outside the exact expected subscription and PoC resource group",
        ),
        (
            _change(
                "Microsoft.KeyVault/vaults",
                "other",
                rid="/subscriptions/00000000-0000-0000-0000-000000000002/resourceGroups/stm-poc-abc123-rg/providers/Microsoft.KeyVault/vaults/other",
            ),
            "outside the exact expected subscription and PoC resource group",
        ),
    ],
)
def test_unreviewed_plan_changes_refuse(change, expected):
    what_if = {"status": "Succeeded", "changes": [*GOOD_WHAT_IF["changes"], change]}
    report, _, _ = _run(what_if=what_if)
    assert any(expected in r for r in report.refusals), report.refusals


@pytest.mark.parametrize(
    "what_if",
    [
        None,
        {"status": "Failed", "changes": []},
        {"changes": []},
        {"changes": GOOD_WHAT_IF["changes"]},
    ],
)
def test_missing_or_failed_what_if_refuses(what_if):
    report, _, _ = _run(what_if=what_if)
    assert not report.passed


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"allowedIngressCidrs": {"value": []}}, "operator's IP ranges"),
        ({"allowedIngressCidrs": {"value": ["0.0.0.0/0"]}}, "far too broad"),
        ({"allowedIngressCidrs": {"value": ["203.0.113.7"]}}, "must be CIDR"),
        ({"allowedIngressCidrs": {"value": ["8.8.8.8/8"]}}, "single public IPv4 host"),
        ({"allowedIngressCidrs": {"value": ["203.0.113.7/32"]}}, "globally routable"),
        ({"allowedIngressCidrs": {"value": ["not-an-ip/32"]}}, "valid IPv4 CIDR"),
        (
            {"postgresAdminPassword": {"value": "x" * 20}},
            "must not contain postgresAdminPassword",
        ),
        ({"budgetContactEmails": {"value": []}}, "budgetContactEmails"),
        (
            {"budgetContactEmails": {"value": ["owner@example.test"]}},
            "non-example address",
        ),
        ({"location": {"value": "westeurope"}}, "doesn't match --region"),
        ({"suffix": {"value": "CHANGEME"}}, "3-8 lowercase letters or digits"),
        (
            {"operatorPrincipalId": {"value": "00000000-0000-0000-0000-000000000000"}},
            "valid non-zero UUID",
        ),
    ],
)
def test_parameter_problems_refuse(params, expected):
    merged = {"parameters": {**PARAMS["parameters"], **params}}
    report, _, _ = _run(parameters=merged)
    assert any(expected in r for r in report.refusals), report.refusals


def test_only_the_reviewed_region_is_allowed():
    report, _, _ = _run(region="westeurope")
    assert any("Region must be one of" in r for r in report.refusals)


@pytest.mark.parametrize(
    "records, expected",
    [
        (None, "No Retail Prices records"),
        ([], "No Retail Prices records"),
        (
            _records("pg-compute", _remove=True),
            "No exact USD pay-as-you-go centralus price record for 'pg-compute'",
        ),
        (_records("pg-compute", skuName="B2S"), "for 'pg-compute'"),
        (_records("pg-compute", meterName="B1MS Reserved"), "for 'pg-compute'"),
        (
            _records(
                "pg-compute",
                productName="Azure Database for MySQL Flexible Server Burstable BS Series Compute",
            ),
            "for 'pg-compute'",
        ),
        (_records("acr-basic", armRegionName="westeurope"), "for 'acr-basic'"),
        (_records("acr-basic", currencyCode="EUR"), "for 'acr-basic'"),
        (_records("acr-basic", type="Reservation"), "for 'acr-basic'"),
        (_records("acr-basic", type="DevTestConsumption"), "for 'acr-basic'"),
        (_records("aca-vcpu", unitOfMeasure="1 Hour"), "unitOfMeasure '1 Hour'"),
        (
            _records("aca-vcpu", effectiveStartDate="2027-01-01T00:00:00Z"),
            "in the future",
        ),
        (_records("aca-vcpu", effectiveStartDate="soon"), "in the future"),
        (
            _records("aca-vcpu", isPrimaryMeterRegion=False),
            "not the primary meter region",
        ),
        (
            _records("aca-vcpu", isPrimaryMeterRegion=None),
            "not the primary meter region",
        ),
        (_records("aca-vcpu", retailPrice="0.1"), "not a non-negative number"),
        (_records("aca-vcpu", retailPrice=-1), "not a non-negative number"),
        (_records("aca-vcpu", retailPrice=float("nan")), "not a non-negative number"),
        (_records("aca-vcpu", retailPrice=float("inf")), "not a non-negative number"),
        (_records("aca-vcpu", tierMinimumUnits=float("nan")), "tierMinimumUnits"),
        (_records("aca-vcpu", tierMinimumUnits=float("inf")), "tierMinimumUnits"),
        (_records("aca-vcpu", retailPrice=0), "zero in every tier"),
        (_records("aca-vcpu", meterId=""), "no meterId"),
    ],
)
def test_mismatched_or_doubtful_price_records_refuse(records, expected):
    report, _, total = _run(price_records=records)
    assert not report.passed
    assert total is None
    assert any(expected in r for r in report.refusals), report.refusals


@pytest.mark.parametrize("line_id", ["acr-basic", "acr-tasks", "keyvault-ops"])
@pytest.mark.parametrize(
    "failure",
    ["missing", "wrong-id", "agreed-wrong-id", "not-primary", "different-tier"],
)
def test_secondary_meter_requires_exact_declared_primary_meter(line_id, failure):
    line = next(line for line in PLAN["lines"] if line["id"] == line_id)
    alias = line["primary_meter"]
    region = line.get("meter_region", PLAN["region"])
    records = copy.deepcopy(RECORDS)
    regional_rows = [r for r in records if _matches_meter(r, line["meter"], region)]
    alias_rows = [
        r for r in records if _matches_meter(r, alias, alias["armRegionName"])
    ]
    assert regional_rows and alias_rows
    if failure == "missing":
        records = [r for r in records if r not in alias_rows]
    elif failure == "wrong-id":
        for r in alias_rows:
            r["meterId"] = "different-meter"
    elif failure == "agreed-wrong-id":
        for r in [*regional_rows, *alias_rows]:
            r["meterId"] = "different-meter"
    elif failure == "not-primary":
        for r in alias_rows:
            r["isPrimaryMeterRegion"] = False
    elif failure == "different-tier":
        for r in alias_rows:
            r["retailPrice"] = float(r["retailPrice"]) + 0.00001

    report, _, total = _run(price_records=records)
    assert not report.passed
    assert total is None
    assert any(line_id in refusal for refusal in report.refusals)


def test_records_from_an_unrelated_service_never_price_a_line():
    pg = next(line for line in PLAN["lines"] if line["id"] == "pg-compute")
    impostor = _record(pg, serviceName="Virtual Machines", retailPrice=0.0001)
    records = [*_records("pg-compute", _remove=True), impostor]
    report, _, _ = _run(price_records=records)
    assert any("for 'pg-compute'" in r for r in report.refusals)


def test_refusal_lists_candidate_records_for_fixing_the_identity():
    report, _, _ = _run(price_records=_records("pg-compute", skuName="B2S"))
    refusal = next(r for r in report.refusals if "for 'pg-compute'" in r)
    assert "Candidates:" in refusal and "B2S" in refusal


def test_two_meters_for_one_identity_is_ambiguous():
    pg = next(line for line in PLAN["lines"] if line["id"] == "pg-compute")
    records = [*RECORDS, _record(pg, meterId="another-meter")]
    report, _, _ = _run(price_records=records)
    assert any("Ambiguous price for 'pg-compute'" in r for r in report.refusals)


def test_tiered_meter_uses_the_highest_tier_price():
    logs = next(line for line in PLAN["lines"] if line["id"] == "log-ingestion")
    free_tier = _record(logs, retailPrice=0)  # same meterId: a free first tier
    records = [*RECORDS, free_tier]
    report, _, total_tiered = _run(price_records=records)
    assert report.passed, report.refusals
    _, _, total_plain = _run()
    assert total_tiered == total_plain


def test_api_prices_drive_the_ceiling_check():
    report, _, _ = _run(price_records=_records("pg-compute", retailPrice=0.5))  # ~$405
    assert any("exceeds the safety ceiling" in r for r in report.refusals)


def test_fetch_reads_only_the_retail_prices_api_and_follows_pages():
    urls = []
    first_page_of = {}

    def fetch(url):
        urls.append(url)
        if "page=2" in url:
            return {"Items": [{"n": 2}], "NextPageLink": None}
        service = url  # first page for each service links to a second page
        first_page_of[service] = True
        return {"Items": [{"n": 1}], "NextPageLink": pf.RETAIL_PRICES_URL + "?page=2"}

    records = pf.fetch_price_records(fetch, PLAN)
    scopes = {
        (line["meter"]["serviceName"], line.get("meter_region", PLAN["region"]))
        for line in PLAN["lines"]
    }
    scopes.update(
        (line["primary_meter"]["serviceName"], line["primary_meter"]["armRegionName"])
        for line in PLAN["lines"]
        if line.get("primary_meter")
    )
    assert len(records) == 2 * len(scopes)
    assert all(u.startswith(pf.RETAIL_PRICES_URL) for u in urls)
    first = [u for u in urls if "page=2" not in u]
    filters = [
        urllib.parse.parse_qs(urllib.parse.urlsplit(u).query).get("$filter", [""])[0]
        for u in first
    ]
    assert all("currencyCode=USD" in u and "Consumption" in u for u in first)
    assert all(
        any(
            f"serviceName eq '{service}'" in f and f"armRegionName eq '{region}'" in f
            for f in filters
        )
        for service, region in scopes
    )
    assert any("armRegionName eq ''" in f for f in filters)
    assert any("armRegionName eq 'Global'" in f for f in filters)


@pytest.mark.parametrize(
    "page, error",
    [
        ({"Items": [], "NextPageLink": "https://evil.example/prices"}, ValueError),
        ({"NoItems": True}, TypeError),
    ],
)
def test_fetch_refuses_foreign_links_and_bad_pages(page, error):
    with pytest.raises(error):
        pf.fetch_price_records(lambda url: page, PLAN)


def test_http_fetch_refuses_other_hosts():
    with pytest.raises(ValueError):
        pf.http_fetch("https://example.com/api/retail/prices")


def test_worst_case_ignores_free_benefits_and_stays_well_under_credit():
    total, lines = pf.worst_case_cost(pf.load_plan(), 27)
    assert 30 < total < 100
    assert all(amount >= 0 for _, amount in lines)


def test_what_if_never_puts_the_password_on_the_command_line(tmp_path):
    seen = {}

    def fake(args):
        seen["args"] = list(args)
        second = [i for i, a in enumerate(args) if a == "--parameters"][1]
        secret_file = Path(args[second + 1][1:])
        seen["mode"] = secret_file.stat().st_mode & 0o777
        seen["content"] = json.loads(secret_file.read_text())
        return json.dumps(GOOD_WHAT_IF)

    params = tmp_path / "p.json"
    params.write_text(json.dumps(PARAMS))
    pf.run_what_if(fake, SUB, "centralus", params, "s3cret-password-value")
    assert "s3cret-password-value" not in " ".join(seen["args"])
    assert seen["mode"] == 0o600
    assert (
        seen["content"]["parameters"]["postgresAdminPassword"]["value"]
        == "s3cret-password-value"
    )


def test_cli_refuses_without_a_password_and_creates_nothing(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.delenv("STM_POC_PG_ADMIN_PASSWORD", raising=False)
    params = tmp_path / "p.json"
    params.write_text(json.dumps(PARAMS))
    prices = tmp_path / "prices.json"
    prices.write_text(json.dumps({"Items": RECORDS}))

    def no_calls(args):
        raise AssertionError("no az call expected")

    code = pf.main(
        [
            "--subscription",
            SUB,
            "--parameters",
            str(params),
            "--credit-remaining",
            "200",
            "--credit-expires",
            "2026-12-31",
            "--teardown-by",
            "2026-12-29",
            "--confirm-portal-checked",
            "--deployment-name",
            "stm-poc-phase1-centralus-abc123",
            "--prices-json",
            str(prices),
        ],
        run=no_calls,
    )
    assert code == 1
    assert "STM_POC_PG_ADMIN_PASSWORD" in capsys.readouterr().out


# ---------------------------------------------------------------- price API URL hardening


@pytest.mark.parametrize(
    "url",
    [
        "https://prices.azure.com/api/retail/prices",
        "https://prices.azure.com/api/retail/prices?currencyCode=USD&$filter=x",
        "https://prices.azure.com:443/api/retail/prices?$skip=100",  # API next-page form
        "https://PRICES.AZURE.COM/api/retail/prices",  # hostnames are case-insensitive
    ],
)
def test_genuine_retail_prices_urls_are_accepted(url):
    assert pf.is_retail_prices_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://prices.azure.com/api/retail/prices",
        "https://prices.azure.com.evil.example/api/retail/prices",
        "https://evil.example/api/retail/prices?x=https://prices.azure.com/api/retail/prices",
        "https://prices.azure.com@evil.example/api/retail/prices",
        "https://user:pw@prices.azure.com/api/retail/prices",
        "https://prices.azure.com:8443/api/retail/prices",
        "https://prices.azure.com/api/retail/prices/../../other",
        "https://prices.azure.com/api/retail/pricesX",
        "https://prices.azure.com/api/retail/prices#frag",
        "https://prices.azure.com:notaport/api/retail/prices",
        "ftp://prices.azure.com/api/retail/prices",
        "",
    ],
)
def test_lookalike_or_unsafe_price_urls_are_refused(url):
    assert not pf.is_retail_prices_url(url)
    with pytest.raises(ValueError):
        pf.http_fetch(url)


def test_pagination_accepts_the_apis_port_443_links_and_refuses_lookalikes():
    def fetch(url):
        if "skip" in url:
            return {"Items": [{"n": 2}], "NextPageLink": None}
        return {
            "Items": [{"n": 1}],
            "NextPageLink": "https://prices.azure.com:443/api/retail/prices?$skip=100",
        }

    scopes = {
        (line["meter"]["serviceName"], line.get("meter_region", PLAN["region"]))
        for line in PLAN["lines"]
    }
    scopes.update(
        (line["primary_meter"]["serviceName"], line["primary_meter"]["armRegionName"])
        for line in PLAN["lines"]
        if line.get("primary_meter")
    )
    assert len(pf.fetch_price_records(fetch, PLAN)) == 2 * len(scopes)

    def lookalike(url):
        return {
            "Items": [],
            "NextPageLink": "https://prices.azure.com.evil.example/api/retail/prices",
        }

    with pytest.raises(ValueError):
        pf.fetch_price_records(lookalike, PLAN)


def test_redirects_are_refused():
    import urllib.error
    import urllib.request

    handler = pf._RefuseRedirects()
    request = urllib.request.Request("https://prices.azure.com/api/retail/prices")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(
            request, None, 302, "Found", {}, "https://evil.example/prices"
        )


def test_a_response_from_another_url_is_refused(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def geturl(self):
            return "https://evil.example/api/retail/prices"

        def read(self):
            return b'{"Items": []}'

    monkeypatch.setattr(pf._OPENER, "open", lambda url, timeout: FakeResponse())
    with pytest.raises(ValueError):
        pf.http_fetch(pf.RETAIL_PRICES_URL)


def test_postgres_capability_available_passes():
    fake = FakeAz()
    report, _, _ = _run(fake)
    assert report.passed, report.refusals
    call = next(
        c for c in fake.calls if c[:3] == ["postgres", "flexible-server", "list-skus"]
    )
    assert call[call.index("--location") + 1] == "centralus"
    assert call[call.index("--subscription") + 1] == SUB


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [
        (
            _pg_capabilities(
                reason="Subscriptions are restricted from provisioning in this region.",
                versions=(),
                skus=(),
            ),
            "restricted for this subscription",
        ),
        (_pg_capabilities(versions=("15", "17")), "version 16 is not offered"),
        (_pg_capabilities(skus=("Standard_B2s",)), "Standard_B1ms is not offered"),
        ([], "No PostgreSQL Flexible Server capabilities"),
        ({"unexpected": "shape"}, "No PostgreSQL Flexible Server capabilities"),
        (RuntimeError("az failed"), "Can't read PostgreSQL Flexible Server"),
    ],
)
def test_postgres_capability_refusals(capabilities, expected):
    report, _, _ = _run(FakeAz(pg_capabilities=capabilities))
    assert not report.passed
    assert any(expected in r for r in report.refusals), report.refusals


def test_b1ms_in_another_edition_does_not_count():
    caps = _pg_capabilities(skus=("Standard_B2s",))
    caps[0]["supportedServerEditions"][1]["supportedServerSkus"].append(
        {"name": "Standard_B1ms"}
    )
    report, _, _ = _run(FakeAz(pg_capabilities=caps))
    assert any("Standard_B1ms is not offered" in r for r in report.refusals)


def test_postgres_constants_match_template():
    module = (pf.HERE / "modules" / "poc.bicep").read_text()
    assert f"version: '{pf.POSTGRES_VERSION}'" in module
    assert f"tier: '{pf.POSTGRES_EDITION}'" in module
    assert f"name: '{pf.POSTGRES_SKU}'" in module


def _with_nested_reason(path, reason="Restricted for this subscription."):
    caps = _pg_capabilities()
    cap = caps[0]
    if path == "version":
        next(v for v in cap["supportedServerVersions"] if v["name"] == "16")[
            "reason"
        ] = reason
    elif path == "edition":
        cap["supportedServerEditions"][0]["reason"] = reason
    elif path == "sku":
        next(
            s
            for s in cap["supportedServerEditions"][0]["supportedServerSkus"]
            if s["name"] == "Standard_B1ms"
        )["reason"] = reason
    return caps


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("version", "PostgreSQL version 16 is restricted"),
        ("edition", "PostgreSQL Burstable edition is restricted"),
        ("sku", "PostgreSQL SKU Standard_B1ms is restricted"),
    ],
)
def test_nested_reason_on_requested_entry_refuses(path, expected):
    report, _, _ = _run(FakeAz(pg_capabilities=_with_nested_reason(path)))
    assert not report.passed
    assert any(expected in r for r in report.refusals), report.refusals


def test_nested_reason_on_unrequested_entries_is_ignored():
    caps = _pg_capabilities()
    cap = caps[0]
    next(v for v in cap["supportedServerVersions"] if v["name"] == "15")["reason"] = "x"
    next(
        s
        for s in cap["supportedServerEditions"][0]["supportedServerSkus"]
        if s["name"] == "Standard_B2s"
    )["reason"] = "x"
    cap["supportedServerEditions"][1]["reason"] = "x"
    report, _, _ = _run(FakeAz(pg_capabilities=caps))
    assert report.passed, report.refusals


def test_null_nested_reasons_pass():
    caps = _pg_capabilities()
    for v in caps[0]["supportedServerVersions"]:
        v["reason"] = None
    for e in caps[0]["supportedServerEditions"]:
        e["reason"] = None
        for sku in e["supportedServerSkus"]:
            sku["reason"] = None
    report, _, _ = _run(FakeAz(pg_capabilities=caps))
    assert report.passed, report.refusals


def test_every_template_resource_namespace_is_a_required_provider():
    """A namespace the template deploys must be checked as Registered first."""
    deployable = {t.split("/")[0] for t in pf.ALLOWED_RESOURCE_TYPES}
    # Resource groups and role assignments are always available on a subscription.
    always_on = {"microsoft.resources", "microsoft.authorization"}
    required = {n.casefold() for n in pf.REQUIRED_PROVIDERS}
    assert deployable - always_on <= required, deployable - always_on - required


def test_unregistered_consumption_provider_refuses():
    report, _, _ = _run(FakeAz(providers={"Microsoft.Consumption": "NotRegistered"}))
    assert any("Microsoft.Consumption" in r for r in report.refusals), report.refusals


# ---------------------------------------------------------------- deployment names, phase 2


def _phase2_what_if(*extra, drop=()):
    unchanged = [{**c, "changeType": "NoChange"} for c in GOOD_WHAT_IF["changes"]]
    creates = [
        _change("Microsoft.App/containerApps", "stm-api"),
        _change("Microsoft.App/jobs", "stm-db-bootstrap"),
        _change("Microsoft.App/jobs", "stm-db-migrate"),
    ]
    creates = [c for c in creates if c["resourceId"].rsplit("/", 1)[-1] not in drop]
    return {"status": "Succeeded", "changes": unchanged + creates + list(extra)}


PHASE2 = {
    "phase": 2,
    "deployment_name": "stm-poc-phase2-centralus-abc123",
    "image_tag": HEAD[:12],
    "what_if": _phase2_what_if(),
}


def test_phase2_with_exact_creates_passes():
    report, rows, _ = _run(**PHASE2)
    assert report.passed, report.refusals
    assert sum(1 for r in rows if r[0] == "Create") == 3


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"deployment_name": None}, "Deployment name must be"),
        ({"deployment_name": "stm-poc-phase1"}, "Deployment name must be"),
        (
            {"deployment_name": "stm-poc-phase2-centralus-abc123"},
            "Deployment name must be",
        ),
        ({"phase": 3}, "Phase must be 1 or 2"),
    ],
)
def test_phase1_deployment_name_refusals(overrides, expected):
    report, _, _ = _run(**overrides)
    assert any(expected in r for r in report.refusals), report.refusals


def test_existing_deployment_name_refuses():
    fake = FakeAz(
        deployments=[{"name": "stm-poc-phase1-centralus-abc123", "location": "eastus2"}]
    )
    report, _, _ = _run(fake)
    assert any("already used" in r and "eastus2" in r for r in report.refusals)


def test_deployment_list_failure_refuses():
    class Broken(FakeAz):
        def __call__(self, args):
            if args[:3] == ["deployment", "sub", "list"]:
                raise RuntimeError("az failed")
            return super().__call__(args)

    report, _, _ = _run(Broken())
    assert any("Can't list subscription deployments" in r for r in report.refusals)


@pytest.mark.parametrize(
    ("what_if", "expected"),
    [
        (_phase2_what_if(drop=("stm-db-migrate",)), "doesn't create"),
        (
            _phase2_what_if(_change("Microsoft.App/jobs", "stm-extra")),
            "would also create",
        ),
        (
            _phase2_what_if(
                _change("Microsoft.KeyVault/vaults", "stmpocabc123kv", change="Modify")
            ),
            "only Create, NoChange and Ignore",
        ),
        (
            _phase2_what_if(
                _change("Microsoft.KeyVault/vaults", "stmpocabc123kv", change="Delete")
            ),
            "only Create, NoChange and Ignore",
        ),
        (
            _phase2_what_if(
                _change("Microsoft.App/jobs", "stm-x", change="Unsupported")
            ),
            "only Create, NoChange and Ignore",
        ),
        (
            {
                "status": "Succeeded",
                "changes": [
                    {
                        **c,
                        "resourceId": c["resourceId"].replace(
                            "stm-poc-abc123-rg", "stm-poc-other-rg"
                        ),
                    }
                    for c in _phase2_what_if()["changes"]
                ],
            },
            "outside the exact expected",
        ),
        (
            {"status": "Failed", "changes": _phase2_what_if()["changes"]},
            "did not succeed",
        ),
    ],
)
def test_phase2_what_if_refusals(what_if, expected):
    report, _, _ = _run(**{**PHASE2, "what_if": what_if})
    assert any(expected in r for r in report.refusals), report.refusals


def test_phase2_create_in_wrong_region_refuses():
    wi = _phase2_what_if()
    wi["changes"][-1]["after"]["location"] = "eastus2"
    report, _, _ = _run(**{**PHASE2, "what_if": wi})
    assert any("not 'centralus'" in r for r in report.refusals), report.refusals


def test_phase1_must_not_create_apps():
    wi = copy.deepcopy(GOOD_WHAT_IF)
    wi["changes"].append(_change("Microsoft.App/jobs", "stm-db-migrate"))
    report, _, _ = _run(what_if=wi)
    assert any("Phase 1 must not create apps" in r for r in report.refusals)


@pytest.mark.parametrize(
    ("overrides", "fake_kwargs", "expected"),
    [
        ({"image_tag": None}, {}, "needs --image-tag"),
        ({"image_tag": "latest"}, {}, "needs --image-tag"),
        ({"image_tag": "fedcba9876"}, {}, "is not this checkout's commit"),
        ({"git_head": None}, {}, "Can't read this checkout's commit"),
        ({"git_dirty": True}, {}, "uncommitted changes"),
        ({}, {"acr_tags": ["0" * 12]}, "isn't in registry"),
        ({}, {"acr_tags": RuntimeError("az failed")}, "isn't in registry"),
        (
            {},
            {"secrets": [{"name": "database-url", "enabled": True}]},
            "missing secret(s)",
        ),
        ({}, {"secrets": RuntimeError("az failed")}, "Can't list secret metadata"),
    ],
)
def test_phase2_input_refusals(overrides, fake_kwargs, expected):
    report, _, _ = _run(FakeAz(**fake_kwargs), **{**PHASE2, **overrides})
    assert any(expected in r for r in report.refusals), report.refusals


def test_phase2_what_if_passes_deploy_apps_and_image_tag(tmp_path):
    seen = {}

    def fake(args):
        seen["args"] = list(args)
        return json.dumps(GOOD_WHAT_IF)

    params = tmp_path / "p.json"
    params.write_text(json.dumps(PARAMS))
    pf.run_what_if(
        fake,
        SUB,
        "centralus",
        params,
        "s3cret-password-value",
        phase=2,
        image_tag="abc1234",
    )
    assert "deployApps=true" in seen["args"] and "imageTag=abc1234" in seen["args"]
    pf.run_what_if(fake, SUB, "centralus", params, "s3cret-password-value")
    assert "deployApps=false" in seen["args"]
    assert not any(a.startswith("imageTag=") for a in seen["args"])


def test_required_secrets_match_template():
    module = (pf.HERE / "modules" / "apps.bicep").read_text()
    referenced = set(
        re.findall(r"kvSecret\(vault\.properties\.vaultUri, '([a-z0-9-]+)'", module)
    )
    assert referenced == set(pf.REQUIRED_SECRETS)


def test_phase2_creates_match_template():
    module = (pf.HERE / "modules" / "apps.bicep").read_text()
    assert "var appName = 'stm-api'" in module
    for _, name in pf.PHASE2_CREATES:
        if name != "stm-api":
            assert f"name: '{name}'" in module


def _secrets(**overrides):
    rows = []
    for name in pf.REQUIRED_SECRETS:
        row = {"name": name, "enabled": True, "expires": None}
        row.update(overrides.get(name, {}))
        rows.append(row)
    return rows


@pytest.mark.parametrize(
    "override",
    [
        {"enabled": False},
        {"enabled": None},
        {"expires": "2026-12-01T00:00:00+00:00"},  # before TODAY
        {"expires": "2026-12-03T23:00:00Z"},  # expires today
        {"expires": "not-a-date"},
    ],
)
def test_phase2_refuses_disabled_or_expired_secret(override):
    fake = FakeAz(secrets=_secrets(**{"db-admin-url": override}))
    report, _, _ = _run(fake, **PHASE2)
    assert any(
        "not enabled or expired" in r and "db-admin-url" in r for r in report.refusals
    ), report.refusals


def test_phase2_accepts_future_expiry():
    fake = FakeAz(
        secrets=_secrets(**{"db-admin-url": {"expires": "2027-01-31T00:00:00Z"}})
    )
    report, _, _ = _run(fake, **PHASE2)
    assert report.passed, report.refusals


@pytest.mark.parametrize("location", [None, "", 42, "eastus2", "Central US"])
def test_phase2_create_without_exact_region_refuses(location):
    wi = _phase2_what_if()
    after = wi["changes"][-1]["after"]
    if location is None:
        after.pop("location")
    else:
        after["location"] = location
    report, _, _ = _run(**{**PHASE2, "what_if": wi})
    assert any("with location" in r for r in report.refusals), report.refusals


def test_global_and_locationless_creates_follow_their_rules():
    wi = copy.deepcopy(GOOD_WHAT_IF)
    wi["changes"].append(_change("Microsoft.Network/privateDnsZones", "zone"))
    wi["changes"].append(_change("Microsoft.Authorization/roleAssignments", "ra"))
    assert _run(what_if=wi)[0].passed
    wi["changes"][-2]["after"]["location"] = "centralus"
    report, _, _ = _run(what_if=wi)
    assert any("not 'global'" in r for r in report.refusals), report.refusals


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git required")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / ".gitignore").write_text("backend/**/__pycache__/\n")
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "main.py").write_text("x = 1\n")
    (tmp_path / "docs").mkdir()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def test_git_state_clean(repo):
    head, dirty = pf.git_state(repo)
    assert head and len(head) == 40 and not dirty


def test_git_state_untracked_app_file_is_dirty(repo):
    (repo / "backend" / "app" / "sneaky.py").write_text("print('not in HEAD')\n")
    assert pf.git_state(repo)[1] is True


def test_git_state_modified_tracked_file_is_dirty(repo):
    (repo / "backend" / "app" / "main.py").write_text("x = 2\n")
    assert pf.git_state(repo)[1] is True


def test_git_state_ignores_untracked_outside_backend_and_gitignored(repo):
    (repo / "poc-prices-2026-12-07.json").write_text("{}")
    (repo / "backend" / "app" / "__pycache__").mkdir()
    (repo / "backend" / "app" / "__pycache__" / "m.pyc").write_bytes(b"x")
    assert pf.git_state(repo)[1] is False


def test_git_state_outside_a_repo_is_unreadable(tmp_path):
    assert pf.git_state(tmp_path) == (None, True)


def test_az_children_never_inherit_the_admin_password(monkeypatch):
    seen = {}

    class Done:
        returncode = 0
        stdout = "{}"

    def fake_run(cmd, **kwargs):
        seen["env"] = kwargs.get("env")
        return Done()

    monkeypatch.setenv(pf.PASSWORD_ENV, "s3cret-password-value")
    monkeypatch.setattr(pf.subprocess, "run", fake_run)
    pf.az(["account", "show"])
    assert seen["env"] is not None
    assert pf.PASSWORD_ENV not in seen["env"]
    assert "s3cret-password-value" not in seen["env"].values()


def test_git_children_never_inherit_the_admin_password(repo, monkeypatch):
    envs = []
    real_run = subprocess.run

    def recording_run(cmd, **kwargs):
        envs.append(kwargs.get("env"))
        return real_run(cmd, **kwargs)

    monkeypatch.setenv(pf.PASSWORD_ENV, "s3cret-password-value")
    monkeypatch.setattr(pf.subprocess, "run", recording_run)
    head, _ = pf.git_state(repo)
    assert head and len(envs) == 4
    for env in envs:
        assert env is not None  # an explicit, scrubbed environment, never inherited
        assert pf.PASSWORD_ENV not in env
        assert "s3cret-password-value" not in env.values()


def test_every_subprocess_call_in_preflight_passes_a_scrubbed_env():
    source = (pf.HERE / "preflight.py").read_text()
    calls = source.count("subprocess.run(")
    assert calls and source.count("env=_child_env()") == calls


def test_phase2_what_if_with_only_the_three_creates_passes():
    """The apps-only Phase 2 template previews nothing but the three new resources."""
    creates = [
        _change("Microsoft.App/containerApps", "stm-api"),
        _change("Microsoft.App/jobs", "stm-db-bootstrap"),
        _change("Microsoft.App/jobs", "stm-db-migrate"),
    ]
    report, rows, _ = _run(
        **{**PHASE2, "what_if": {"status": "Succeeded", "changes": creates}}
    )
    assert report.passed, report.refusals
    assert [r[0] for r in rows] == ["Create", "Create", "Create"]


def test_printed_refusals_and_notes_redact_subscription_ids(capsys):
    rid = (
        "/subscriptions/66ffc4f9-e962-4f29-b5d5-b20ca22db326/resourceGroups/"
        "stm-poc-a83b6f-rg/providers/Microsoft.Network/virtualNetworks/v"
    )
    assert pf.redact(f"what-if would Modify {rid}; stop") == (
        "what-if would Modify /subscriptions/<subscription>/resourceGroups/"
        "stm-poc-a83b6f-rg/providers/Microsoft.Network/virtualNetworks/v; stop"
    )
    assert pf.redact("no ids here") == "no ids here"
    source = (pf.HERE / "preflight.py").read_text()
    assert 'print(f"  - {redact(refusal)}", file=sys.stderr)' in source
    assert 'print(f"note: {redact(note)}")' in source
