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
POC = (ROOT / "modules" / "poc.bicep").read_text()
APPS = (ROOT / "modules" / "apps.bicep").read_text()
MODULE = POC + "\n" + APPS
SOURCE = MAIN + "\n" + MODULE
PHASE1_ONLY_TYPES = {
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
    "microsoft.consumption/budgets",
}


def _declarations(text: str) -> list[tuple[str, str, bool]]:
    """(symbol, type, is_existing) for every resource declaration in a Bicep file."""
    return [
        (name, rtype.lower(), bool(existing))
        for name, rtype, existing in re.findall(
            r"^resource (\w+) '([^@']+)@[^']+'( existing)?", text, re.MULTILINE
        )
    ]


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
    assert "module apps 'modules/apps.bicep' = if (deployApps)" in MAIN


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
    untaggable = {
        "microsoft.authorization/roleassignments",
        "microsoft.dbforpostgresql/flexibleservers/databases",
        "microsoft.consumption/budgets",
    }
    for name, rtype, existing in _declarations(MODULE):
        if existing or rtype in untaggable:
            continue
        assert "tags: tags" in _resource_block(name), name


# ------------------------------------------------- Phase 2 is apps-only (no redeploys)


def test_phase2_module_deploys_only_the_app_and_jobs():
    deployable = {(n, t) for n, t, existing in _declarations(APPS) if not existing}
    assert deployable == {
        ("api", "microsoft.app/containerapps"),
        ("bootstrapJob", "microsoft.app/jobs"),
        ("migrateJob", "microsoft.app/jobs"),
    }


def test_phase2_module_only_reads_phase1_resources():
    referenced = {t for _, t, existing in _declarations(APPS) if existing}
    assert referenced and referenced <= PHASE1_ONLY_TYPES
    for _, rtype, existing in _declarations(APPS):
        if rtype in PHASE1_ONLY_TYPES:
            assert existing, f"Phase 2 must not deploy {rtype}"


def test_phase1_module_has_no_apps_or_jobs():
    types = {t for _, t, _ in _declarations(POC)}
    assert not types & {"microsoft.app/containerapps", "microsoft.app/jobs"}
    assert all(not existing for _, _, existing in _declarations(POC))


def test_main_routes_phases_without_redeploying_phase1():
    assert (
        "resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = if (!deployApps)"
        in MAIN
    )
    assert "module poc 'modules/poc.bicep' = if (!deployApps)" in MAIN
    assert "module apps 'modules/apps.bicep' = if (deployApps)" in MAIN
    assert MAIN.count("module ") == 2
    assert all(not existing for _, _, existing in _declarations(MAIN))


def test_apps_subnet_cidr_matches_phase1_network():
    pattern = r"^var appsSubnetCidr = '([0-9./]+)'"
    poc = re.search(pattern, POC, re.MULTILINE)
    apps = re.search(pattern, APPS, re.MULTILINE)
    assert poc and apps and poc.group(1) == apps.group(1)


def test_phase2_existing_names_match_phase1_names():
    for rtype, name in (
        ("Microsoft.App/managedEnvironments", "'stm-poc-${suffix}-env'"),
        ("Microsoft.ManagedIdentity/userAssignedIdentities", "'stm-poc-${suffix}-id'"),
        ("Microsoft.ContainerRegistry/registries", "'stmpoc${suffix}acr'"),
        ("Microsoft.KeyVault/vaults", "'stmpoc${suffix}kv'"),
    ):
        assert re.search(
            rf"^resource \w+ '{re.escape(rtype)}@[^']+' = {{\n  name: {re.escape(name)}",
            POC,
            re.MULTILINE,
        ), rtype
        assert re.search(
            rf"^resource \w+ '{re.escape(rtype)}@[^']+' existing = {{\n  name: {re.escape(name)}",
            APPS,
            re.MULTILINE,
        ), rtype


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
        if r.get("existing"):  # Phase 2's read-only references to Phase 1 resources
            continue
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


def test_compiled_phase2_deployment_only_creates_the_app_and_jobs():
    deployments = [
        r
        for r in _walk(_compiled())
        if r["type"].lower() == "microsoft.resources/deployments"
    ]
    (apps,) = [d for d in deployments if d.get("name") == "stm-poc-apps"]
    assert "not(" not in json.dumps(apps.get("condition", ""))  # deployApps itself
    nested = apps["properties"]["template"]
    deployable = {r["type"].lower() for r in _walk(nested) if not r.get("existing")}
    assert deployable == {"microsoft.app/containerapps", "microsoft.app/jobs"}
    (poc,) = [d for d in deployments if d.get("name") == "stm-poc-resources"]
    assert "not(" in json.dumps(poc.get("condition", ""))  # only when not deployApps


def test_compiled_template_secure_password_has_no_default_and_no_open_ranges():
    template = _compiled()
    text = json.dumps(template)
    assert "0.0.0.0/0" not in text
    params = template["parameters"]
    assert params["postgresAdminPassword"]["type"].lower() == "securestring"
    assert "defaultValue" not in params["postgresAdminPassword"]
