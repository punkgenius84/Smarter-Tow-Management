// Smarter Tow Management: Azure proof of concept (synthetic data only).
//
// NOT production. Not redundant (no HA, single zone), 7-day PITR only, no custom domain,
// ingress restricted to the operator's IP ranges. See docs/azure-poc/README.md.
//
// Deployed at subscription scope so `az deployment sub what-if` can preview the whole plan,
// including the resource group, before anything exists. Run infra/azure-poc/preflight.py
// first; it refuses unless the subscription is a free trial with its spending limit on.
targetScope = 'subscription'

@description('Region. Only regions reviewed for this PoC are allowed.')
@allowed([
  'centralus'
])
param location string = 'centralus'

@description('Short suffix that makes globally unique names (lowercase letters/digits, 3-8 chars).')
@minLength(3)
@maxLength(8)
param suffix string

@description('Operator public IP ranges (CIDR) allowed to reach the API. At least one; never the whole internet.')
@minLength(1)
param allowedIngressCidrs array

@description('Object ID of the operator who will set Key Vault secrets (Key Vault Secrets Officer).')
param operatorPrincipalId string

@description('PostgreSQL administrator login (used only by the one-time bootstrap job).')
param postgresAdminLogin string = 'stmadmin'

@description('PostgreSQL administrator password. Supply at deploy time; never commit it.')
@secure()
@minLength(16)
param postgresAdminPassword string

@description('Phase 2 only: deploy the container app and jobs once the image is pushed and Key Vault secrets exist.')
param deployApps bool = false

@description('Image tag in the PoC registry (for example the git commit SHA). Used only when deployApps is true.')
param imageTag string = 'unset'

@description('Monthly budget for the resource group in USD. Alerts only; it does not stop spending.')
@minValue(1)
@maxValue(100)
param budgetAmount int = 50

@description('Budget alert recipients.')
@minLength(1)
param budgetContactEmails array

@description('First day of the current month, YYYY-MM-01 (budgets must start on a month boundary).')
param budgetStartDate string

var resourceGroupName = 'stm-poc-${suffix}-rg'
var tags = {
  'stm-poc': 'true'
  data: 'synthetic-only'
  'managed-by': 'bicep:infra/azure-poc'
  'teardown-by': '2026-12-29'
}

// Phase 1 (deployApps=false) creates the resource group and the shared infrastructure.
// Phase 2 (deployApps=true) deploys ONLY the API app and the two jobs (modules/apps.bicep),
// which reference the Phase 1 resources as `existing`. Phase 2 therefore never re-PUTs the
// resource group, network, database, registry, vault, identity, environment, logs, budget
// or role assignments, so it can't reset their server-side settings.
resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = if (!deployApps) {
  name: resourceGroupName
  location: location
  tags: tags
}

module poc 'modules/poc.bicep' = if (!deployApps) {
  name: 'stm-poc-resources'
  scope: resourceGroup(resourceGroupName)
  dependsOn: [
    rg
  ]
  params: {
    location: location
    suffix: suffix
    tags: tags
    operatorPrincipalId: operatorPrincipalId
    postgresAdminLogin: postgresAdminLogin
    postgresAdminPassword: postgresAdminPassword
    budgetAmount: budgetAmount
    budgetContactEmails: budgetContactEmails
    budgetStartDate: budgetStartDate
  }
}

module apps 'modules/apps.bicep' = if (deployApps) {
  name: 'stm-poc-apps'
  scope: resourceGroup(resourceGroupName)
  params: {
    location: location
    suffix: suffix
    tags: tags
    allowedIngressCidrs: allowedIngressCidrs
    imageTag: imageTag
  }
}

output resourceGroup string = resourceGroupName
output registryLoginServer string = deployApps ? 'see the Phase 1 deployment' : poc!.outputs.registryLoginServer
output keyVaultName string = deployApps ? 'see the Phase 1 deployment' : poc!.outputs.keyVaultName
output postgresHost string = deployApps ? 'see the Phase 1 deployment' : poc!.outputs.postgresHost
output apiUrl string = deployApps ? apps!.outputs.apiUrl : 'not deployed (deployApps=false)'
