// Resource-group contents for the Smarter Tow Management Azure PoC.
// SKUs are fixed literals (not parameters) so tests/test_template_guardrails.py can prove
// the compiled template only contains the reviewed, low-cost SKUs.

param location string
param suffix string
param tags object
param allowedIngressCidrs array
param operatorPrincipalId string
param postgresAdminLogin string
@secure()
param postgresAdminPassword string
param deployApps bool
param imageTag string
param budgetAmount int
param budgetContactEmails array
param budgetStartDate string

var vnetCidr = '10.40.0.0/16'
var appsSubnetCidr = '10.40.0.0/27' // Container Apps environment (workload profiles, Consumption only)
var dbSubnetCidr = '10.40.1.0/28' // PostgreSQL private access
var appName = 'stm-api'
var dbName = 'smarter_tow'

// Built-in role definition IDs.
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var kvSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'
var kvSecretsOfficerRoleId = 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'

// ---------------------------------------------------------------- logging

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'stm-poc-${suffix}-logs'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    workspaceCapping: {
      dailyQuotaGb: json('0.1') // hard daily ingestion cap: logs stop, spend doesn't grow
    }
  }
}

// ---------------------------------------------------------------- network

resource vnet 'Microsoft.Network/virtualNetworks@2024-01-01' = {
  name: 'stm-poc-${suffix}-vnet'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        vnetCidr
      ]
    }
    subnets: [
      {
        name: 'apps'
        properties: {
          addressPrefix: appsSubnetCidr
          delegations: [
            {
              name: 'containerapps'
              properties: {
                serviceName: 'Microsoft.App/environments'
              }
            }
          ]
        }
      }
      {
        name: 'postgres'
        properties: {
          addressPrefix: dbSubnetCidr
          delegations: [
            {
              name: 'postgres'
              properties: {
                serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers'
              }
            }
          ]
        }
      }
    ]
  }
}

resource dbDns 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'stm-poc-${suffix}.private.postgres.database.azure.com'
  location: 'global'
  tags: tags
}

resource dbDnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: dbDns
  name: 'stm-poc-vnet-link'
  location: 'global'
  tags: tags
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: vnet.id
    }
  }
}

// ---------------------------------------------------------------- database

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: 'stm-poc-${suffix}-pg'
  location: location
  tags: tags
  sku: {
    name: 'Standard_B1ms' // the free-account eligible size; no HA on Burstable
    tier: 'Burstable'
  }
  properties: {
    version: '16'
    administratorLogin: postgresAdminLogin
    administratorLoginPassword: postgresAdminPassword
    storage: {
      storageSizeGB: 32
      autoGrow: 'Disabled'
    }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
    network: {
      delegatedSubnetResourceId: vnet.properties.subnets[1].id
      privateDnsZoneArmResourceId: dbDns.id
      publicNetworkAccess: 'Disabled'
    }
    authConfig: {
      passwordAuth: 'Enabled'
      activeDirectoryAuth: 'Disabled'
    }
  }
  dependsOn: [
    dbDnsLink
  ]
}

resource database 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: dbName
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
}

// ---------------------------------------------------------------- identity, registry, secrets

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'stm-poc-${suffix}-id'
  location: location
  tags: tags
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'stmpoc${suffix}acr'
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false // anonymous pull is off by default (and not offered on Basic)
    publicNetworkAccess: 'Enabled' // Basic has no private networking; pushes need an Entra sign-in
  }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, acrPullRoleId)
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'stmpoc${suffix}kv'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    // Purge protection is deliberately off so teardown can purge synthetic secrets.
    // Production vaults must turn it on.
    publicNetworkAccess: 'Enabled'
  }
}

resource vaultReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, identity.id, kvSecretsUserRoleId)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsUserRoleId)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource vaultOperator 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, operatorPrincipalId, kvSecretsOfficerRoleId)
  scope: vault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsOfficerRoleId)
    principalId: operatorPrincipalId
    principalType: 'User'
  }
}

// ---------------------------------------------------------------- container apps

resource appsEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'stm-poc-${suffix}-env'
  location: location
  tags: tags
  properties: {
    zoneRedundant: false
    vnetConfiguration: {
      infrastructureSubnetId: vnet.properties.subnets[0].id
      internal: false
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

var image = '${registry.properties.loginServer}/stm-api:${imageTag}'
var apiOrigin = 'https://${appName}.${appsEnv.properties.defaultDomain}'

func kvSecret(vaultUri string, name string, identityId string) object => {
  name: name
  keyVaultUrl: '${vaultUri}secrets/${name}'
  identity: identityId
}

var commonEnv = [
  {
    name: 'APP_ENV'
    value: 'staging'
  }
  {
    name: 'LOG_LEVEL'
    value: 'INFO'
  }
  {
    name: 'DB_CONNECT_TIMEOUT'
    value: '5'
  }
]

resource api 'Microsoft.App/containerApps@2024-03-01' = if (deployApps) {
  name: appName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: appsEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
        ipSecurityRestrictions: [for (cidr, i) in allowedIngressCidrs: {
          name: 'operator-${i}'
          action: 'Allow'
          ipAddressRange: cidr
        }]
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: identity.id
        }
      ]
      // The web process gets the runtime credential only (ADR-0007): no migrator or admin URL.
      secrets: [
        kvSecret(vault.properties.vaultUri, 'database-url', identity.id)
        kvSecret(vault.properties.vaultUri, 'auth-rate-limit-key', identity.id)
        kvSecret(vault.properties.vaultUri, 'auth-csrf-key', identity.id)
        kvSecret(vault.properties.vaultUri, 'auth-mfa-key', identity.id)
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: image
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: concat(commonEnv, [
            {
              name: 'DATABASE_URL'
              secretRef: 'database-url'
            }
            {
              name: 'AUTH_RATE_LIMIT_KEY'
              secretRef: 'auth-rate-limit-key'
            }
            {
              name: 'AUTH_CSRF_KEY'
              secretRef: 'auth-csrf-key'
            }
            {
              name: 'AUTH_MFA_KEY'
              secretRef: 'auth-mfa-key'
            }
            {
              name: 'COOKIE_SECURE'
              value: 'true'
            }
            {
              name: 'TRUSTED_ORIGINS'
              value: apiOrigin
            }
            {
              // Only the platform's ingress proxies, which run in the apps subnet. Never '*'.
              name: 'FORWARDED_ALLOW_IPS'
              value: appsSubnetCidr
            }
          ])
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: '/api/v1/health'
                port: 8000
              }
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/api/v1/ready'
                port: 8000
              }
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0 // scale to zero: stays inside the monthly free grant when idle
        maxReplicas: 1
      }
    }
  }
}

resource bootstrapJob 'Microsoft.App/jobs@2024-03-01' = if (deployApps) {
  name: 'stm-db-bootstrap'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: appsEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 600
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: identity.id
        }
      ]
      secrets: [
        kvSecret(vault.properties.vaultUri, 'db-admin-url', identity.id)
        kvSecret(vault.properties.vaultUri, 'migrator-password', identity.id)
        kvSecret(vault.properties.vaultUri, 'app-password', identity.id)
      ]
    }
    template: {
      containers: [
        {
          name: 'bootstrap'
          image: image
          command: [
            'python'
          ]
          args: [
            '-m'
            'app.db_roles'
            'bootstrap'
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: concat(commonEnv, [
            {
              name: 'STM_DB_ADMIN_URL'
              secretRef: 'db-admin-url'
            }
            {
              name: 'STM_MIGRATOR_PASSWORD'
              secretRef: 'migrator-password'
            }
            {
              name: 'STM_APP_PASSWORD'
              secretRef: 'app-password'
            }
          ])
        }
      ]
    }
  }
}

resource migrateJob 'Microsoft.App/jobs@2024-03-01' = if (deployApps) {
  name: 'stm-db-migrate'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: appsEnv.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 900
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: identity.id
        }
      ]
      secrets: [
        kvSecret(vault.properties.vaultUri, 'migration-database-url', identity.id)
      ]
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: image
          // Release contract steps 1-3 for the migration job (docs/DEPLOYMENT.md section 3).
          command: [
            'sh'
            '-c'
          ]
          args: [
            'python -m app.config_check --for migrate && alembic upgrade head && python -m app.db_roles grant'
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: concat(commonEnv, [
            {
              name: 'MIGRATION_DATABASE_URL'
              secretRef: 'migration-database-url'
            }
          ])
        }
      ]
    }
  }
}

// ---------------------------------------------------------------- cost alert

resource budget 'Microsoft.Consumption/budgets@2023-05-01' = {
  name: 'stm-poc-${suffix}-budget'
  properties: {
    category: 'Cost'
    amount: budgetAmount
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: budgetStartDate
    }
    notifications: {
      actual50: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 50
        thresholdType: 'Actual'
        contactEmails: budgetContactEmails
      }
      actual80: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: budgetContactEmails
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: budgetContactEmails
      }
    }
  }
}

output registryLoginServer string = registry.properties.loginServer
output keyVaultName string = vault.name
output postgresHost string = postgres.properties.fullyQualifiedDomainName
output apiUrl string = deployApps ? apiOrigin : 'not deployed (deployApps=false)'
