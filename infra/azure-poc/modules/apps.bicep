// Phase 2 resource-group contents for the Smarter Tow Management Azure PoC: only the API
// container app and the two database jobs. Every Phase 1 resource they depend on is
// declared `existing`, so a Phase 2 deployment can't PUT (and so can't reset or drift)
// the network, database, registry, vault, identity, environment, logs, budget or role
// assignments. tests/test_template_guardrails.py enforces this.

param location string
param suffix string
param tags object
param allowedIngressCidrs array
param imageTag string

var appName = 'stm-api'
// Must equal poc.bicep's Container Apps subnet (the environment's proxies forward from it);
// tests/test_template_guardrails.py checks the two literals match.
var appsSubnetCidr = '10.40.0.0/27'

// ---------------------------------------------------------------- Phase 1 (read-only)

resource appsEnv 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: 'stm-poc-${suffix}-env'
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'stm-poc-${suffix}-id'
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: 'stmpoc${suffix}acr'
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: 'stmpoc${suffix}kv'
}

// ---------------------------------------------------------------- apps and jobs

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

resource api 'Microsoft.App/containerApps@2024-03-01' = {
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

resource bootstrapJob 'Microsoft.App/jobs@2024-03-01' = {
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

resource migrateJob 'Microsoft.App/jobs@2024-03-01' = {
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

output apiUrl string = apiOrigin
