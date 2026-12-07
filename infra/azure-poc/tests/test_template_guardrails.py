"""Guardrails on the PoC template: only reviewed, low-cost resources and safe settings.

Source checks always run. Compiled-template checks run when STM_POC_COMPILED points at
``az bicep build`` output; CI sets STM_POC_REQUIRE_COMPILED=1 so they can't be skipped there.
"""

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAIN = (ROOT / "main.bicep").read_text()
MODULE = (ROOT / "modules" / "poc.bicep").read_text()
SOURCE = MAIN + "\n" + MODULE

ALLOWED_TYPES = {
    "microsoft.resources/resourcegroups",
    "microsoft.resources/deployments",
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


def _resource_block(name: str) -> str:
    start = MODULE.index(f"resource {name} ")
    nxt = MODULE.find("\nresource ", start + 1)
    return MODULE[start : nxt if nxt != -1 else len(MODULE)]


# ---------------------------------------------------------------- source checks


def test_only_reviewed_resource_types_are_declared():
    declared = {
        t.lower() for t in re.findall(r"^resource \w+ '([^@']+)@", SOURCE, re.MULTILINE)
    }
    assert declared, "no resources found"
    assert declared <= ALLOWED_TYPES, declared - ALLOWED_TYPES


def test_database_is_the_cheapest_non_ha_private_config():
    pg = _resource_block("postgres")
    for needle in (
        "name: 'Standard_B1ms'",
        "tier: 'Burstable'",
        "version: '16'",
        "storageSizeGB: 32",
        "autoGrow: 'Disabled'",
        "geoRedundantBackup: 'Disabled'",
        "mode: 'Disabled'",
        "publicNetworkAccess: 'Disabled'",
        "delegatedSubnetResourceId:",
    ):
        assert needle in pg, needle


def test_registry_is_basic_without_admin_user_or_anonymous_pull():
    acr = _resource_block("registry")
    assert "name: 'Basic'" in acr
    assert "adminUserEnabled: false" in acr
    assert "anonymousPullEnabled: true" not in acr


def test_api_ingress_is_https_only_ip_restricted_and_capped_at_one_replica():
    api = _resource_block("api")
    assert "allowInsecure: false" in api
    assert "ipSecurityRestrictions: [for (cidr, i) in allowedIngressCidrs" in api
    assert "action: 'Allow'" in api
    assert "minReplicas: 0" in api and "maxReplicas: 1" in api
    assert "if (deployApps)" in api


def test_web_process_gets_only_the_runtime_database_credential():
    api = _resource_block("api")
    assert "'database-url'" in api
    for forbidden in (
        "migration-database-url",
        "db-admin-url",
        "migrator-password",
        "app-password",
    ):
        assert forbidden not in api, forbidden
    assert "value: '*'" not in api  # FORWARDED_ALLOW_IPS must never be '*'


def test_logs_have_a_hard_daily_cap():
    assert "dailyQuotaGb: json('0.1')" in _resource_block("logs")


def test_no_wide_open_networks_or_costly_skus_anywhere():
    for forbidden in (
        "0.0.0.0",
        "ZoneRedundant",
        "GeneralPurpose",
        "MemoryOptimized",
        "Standard_D",
        "Premium",
        "adminUserEnabled: true",
        "zoneRedundant: true",
    ):
        assert forbidden not in SOURCE, forbidden


def test_admin_password_is_secure_with_no_default():
    match = re.search(
        r"@secure\(\)\n@minLength\(16\)\nparam postgresAdminPassword string\n", MAIN
    )
    assert match, "postgresAdminPassword must be @secure, min 16, no default"


def test_region_is_restricted_and_everything_is_tagged_synthetic():
    assert "@allowed([\n  'centralus'\n])" in MAIN
    assert "data: 'synthetic-only'" in MAIN and "'stm-poc': 'true'" in MAIN
    taggable = re.findall(r"^resource (\w+) '([^@']+)@", MODULE, re.MULTILINE)
    untaggable = {
        "microsoft.authorization/roleassignments",
        "microsoft.dbforpostgresql/flexibleservers/databases",
        "microsoft.consumption/budgets",
    }
    for name, rtype in taggable:
        if rtype.lower() in untaggable:
            continue
        assert "tags: tags" in _resource_block(name), name


# ---------------------------------------------------------------- compiled-template checks


def _compiled():
    path = os.environ.get("STM_POC_COMPILED")
    if not path or not Path(path).exists():
        if os.environ.get("STM_POC_REQUIRE_COMPILED") == "1":
            pytest.fail(
                "STM_POC_COMPILED must point at the az bicep build output in CI"
            )
        pytest.skip(
            "compiled template not available (CI compiles it with az bicep build)"
        )
    return json.loads(Path(path).read_text())


def _walk(template):
    resources = template.get("resources") or []
    if isinstance(resources, dict):  # languageVersion 2.0 uses symbolic names
        resources = list(resources.values())
    for resource in resources:
        yield resource
        nested = ((resource.get("properties") or {}).get("template")) or None
        if isinstance(nested, dict):
            yield from _walk(nested)


def test_compiled_template_has_only_reviewed_types_and_no_marketplace_plans():
    resources = list(_walk(_compiled()))
    types = {r["type"].lower() for r in resources}
    assert types <= ALLOWED_TYPES, types - ALLOWED_TYPES
    assert all("plan" not in r for r in resources)


def test_compiled_template_skus_and_settings():
    by_type = {}
    for r in _walk(_compiled()):
        by_type.setdefault(r["type"].lower(), []).append(r)
    (pg,) = by_type["microsoft.dbforpostgresql/flexibleservers"]
    assert pg["sku"] == {"name": "Standard_B1ms", "tier": "Burstable"}
    props = pg["properties"]
    assert props["highAvailability"]["mode"] == "Disabled"
    assert props["backup"]["geoRedundantBackup"] == "Disabled"
    assert props["network"]["publicNetworkAccess"] == "Disabled"
    (acr,) = by_type["microsoft.containerregistry/registries"]
    assert (
        acr["sku"]["name"] == "Basic" and acr["properties"]["adminUserEnabled"] is False
    )
    (api,) = by_type["microsoft.app/containerapps"]
    ingress = api["properties"]["configuration"]["ingress"]
    assert ingress["allowInsecure"] is False
    assert "ipSecurityRestrictions" in json.dumps(ingress)
    assert api["properties"]["template"]["scale"]["maxReplicas"] <= 1


def test_compiled_template_secure_password_has_no_default_and_no_open_ranges():
    template = _compiled()
    text = json.dumps(template)
    assert "0.0.0.0/0" not in text
    params = template["parameters"]
    assert params["postgresAdminPassword"]["type"].lower() == "securestring"
    assert "defaultValue" not in params["postgresAdminPassword"]
