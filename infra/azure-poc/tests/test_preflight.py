"""Preflight refuses on anything uncertain and passes only a fully confirmed plan."""

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preflight as pf

SUB = "00000000-0000-0000-0000-000000000001"
RG = f"/subscriptions/{SUB}/resourceGroups/stm-poc-abc123-rg"
TODAY = dt.date(2026, 12, 3)
EXPIRES = dt.date(2026, 12, 31)
TEARDOWN = dt.date(2026, 12, 29)
PARAMS = {
    "parameters": {
        "suffix": {"value": "abc123"},
        "allowedIngressCidrs": {"value": ["203.0.113.7/32"]},
        "operatorPrincipalId": {"value": "11111111-1111-1111-1111-111111111111"},
        "budgetContactEmails": {"value": ["owner@example.test"]},
        "budgetStartDate": {"value": "2026-12-01"},
    }
}


def _change(rtype, name, sku=None, change="Create", rid=None, props_sku=None):
    after = {"type": rtype, "name": name}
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
VERIFIED = {
    "region": "eastus2",
    "prices": [
        {
            "id": line["id"],
            "unit": line["unit"],
            "price": line["planning_price"],
            "source": "https://azure.microsoft.com/en-us/pricing/calculator/",
            "checked": "2026-12-03",
        }
        for line in PLAN["lines"]
    ],
}


def _prices(line_id, change):
    """VERIFIED with one line's entry changed (or removed when change is None)."""
    prices = []
    for entry in VERIFIED["prices"]:
        if entry["id"] == line_id:
            if change is None:
                continue
            entry = {**entry, **change}
        prices.append(entry)
    return {**VERIFIED, "prices": prices}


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


class FakeAz:
    def __init__(
        self,
        *,
        quota="FreeTrial_2014-09-01",
        limit="On",
        state="Enabled",
        providers=None,
    ):
        self.quota, self.limit, self.state = quota, limit, state
        self.providers = providers or {}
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
        raise AssertionError(f"unexpected az call {args}")


def _run(fake=None, **overrides):
    kwargs = {
        "run": fake or FakeAz(),
        "subscription": SUB,
        "region": "eastus2",
        "parameters": PARAMS,
        "remaining": 200.0,
        "expires": EXPIRES,
        "teardown_by": TEARDOWN,
        "today": TODAY,
        "portal_checked": True,
        "what_if": GOOD_WHAT_IF,
        "verified_prices": VERIFIED,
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
    assert verbs <= {("account", "show"), ("rest", "--method"), ("provider", "show")}
    assert all(call[2] == "get" for call in fake.calls if call[0] == "rest")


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
        ({"remaining": 60.0}, "exceeds the safety ceiling"),
        ({"teardown_by": dt.date(2026, 12, 3)}, "must be in the future"),
    ],
)
def test_credit_and_dates_refuse(overrides, expected):
    report, _, _ = _run(**overrides)
    assert any(expected in r for r in report.refusals), report.refusals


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
            "outside the PoC resource group",
        ),
    ],
)
def test_unreviewed_plan_changes_refuse(change, expected):
    what_if = {"status": "Succeeded", "changes": [*GOOD_WHAT_IF["changes"], change]}
    report, _, _ = _run(what_if=what_if)
    assert any(expected in r for r in report.refusals), report.refusals


@pytest.mark.parametrize(
    "what_if", [None, {"status": "Failed", "changes": []}, {"changes": []}]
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
        (
            {"postgresAdminPassword": {"value": "x" * 20}},
            "must not contain postgresAdminPassword",
        ),
        ({"budgetContactEmails": {"value": []}}, "budgetContactEmails"),
        ({"location": {"value": "westeurope"}}, "doesn't match --region"),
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
    "verified, expected",
    [
        (None, "No verified prices"),
        ({}, "No verified prices"),
        ({**VERIFIED, "region": "westeurope"}, "region eastus2"),
        (_prices("pg-compute", None), "'pg-compute' is not verified: missing"),
        (_prices("pg-compute", {"price": None}), "positive number"),
        (_prices("pg-compute", {"price": 0}), "positive number"),
        (_prices("pg-compute", {"unit": "month"}), "unit must be 'hour'"),
        (
            _prices("aca-vcpu", {"source": "https://example.com/prices"}),
            "Microsoft pricing URL",
        ),
        (_prices("aca-vcpu", {"source": ""}), "Microsoft pricing URL"),
        (_prices("log-ingestion", {"checked": "2026-11-25"}), "more than 7 days ago"),
        (_prices("log-ingestion", {"checked": "2026-12-04"}), "no later than today"),
        (_prices("log-ingestion", {"checked": "soon"}), "no later than today"),
        (
            {
                **VERIFIED,
                "prices": [*VERIFIED["prices"], {"id": "surprise", "unit": "hour"}],
            },
            "unknown lines: surprise",
        ),
    ],
)
def test_unverified_prices_refuse(verified, expected):
    report, _, _ = _run(verified_prices=verified)
    assert not report.passed
    assert any(expected in r for r in report.refusals), report.refusals


def test_any_unverified_price_blocks_the_cost_check():
    report, _, total = _run(verified_prices=_prices("acr-basic", None))
    assert total is None
    assert any("without verified prices" in r for r in report.refusals)


def test_verified_prices_drive_the_ceiling_check():
    expensive = _prices("pg-compute", {"price": 0.5})  # ~$324 over 27 days
    report, _, _ = _run(verified_prices=expensive)
    assert any("exceeds the safety ceiling" in r for r in report.refusals)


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
    pf.run_what_if(fake, SUB, "eastus2", params, "s3cret-password-value")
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
    prices.write_text(json.dumps(VERIFIED))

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
            "--verified-prices",
            str(prices),
        ],
        run=no_calls,
    )
    assert code == 1
    assert "STM_POC_PG_ADMIN_PASSWORD" in capsys.readouterr().out
