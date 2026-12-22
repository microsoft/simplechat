// mapServer.bicep
// The SimpleChat shared map server, deployed next to an existing SimpleChat deployment.
//
// It runs as a Linux container on SimpleChat's App Service plan, with its own user-assigned
// managed identity. That identity pulls the image from SimpleChat's registry, reads and writes
// the map server's own Cosmos DB database ("mapserver") in SimpleChat's Cosmos DB account, and,
// when an Azure Maps account is used, reads map tiles and answers location lookups from it. Nothing here holds a key.
//
// The Entra app registration that issues the map server's token audience and its
// MapServer.ActOnBehalf app role can't be created by Bicep, so Deploy-MapServer.ps1 creates it
// first and passes its app ID in. Every resource referenced here must be in this resource group.

targetScope = 'resourceGroup'

@description('Azure region. Defaults to the resource group\'s region.')
param location string = resourceGroup().location

@description('Name of the map server web app, such as <simplechat-app>-mapserver.')
@minLength(2)
@maxLength(60)
param mapServerName string

@description('Resource ID of the App Service plan to run on: normally SimpleChat\'s own plan.')
param appServicePlanId string

@description('Name of the Azure Container Registry that holds the image.')
param acrName string

@description('Image name and tag in that registry, such as simplechat-map-server:20261206-1200.')
param containerImage string

@description('Name of SimpleChat\'s Cosmos DB account. The map server gets its own database in it.')
param cosmosAccountName string

@description('How the map server\'s Cosmos DB containers are provisioned. Use serverless for a serverless account.')
@allowed([
  'autoscale'
  'serverless'
])
param cosmosThroughputMode string = 'autoscale'

@description('Autoscale maximum RU/s for each map server container.')
@minValue(1000)
param cosmosMaxThroughput int = 1000

@description('Application (client) ID of the map server\'s Entra app registration.')
param apiAppId string

@description('Object IDs of callers allowed without the app role. Use only when the role can\'t be assigned.')
param allowedCallerIds array = []

@description('Azure Maps for tiles and location lookups: none (features draw on black, no lookups), existing (use azureMapsAccountName) or new (create it).')
@allowed([
  'none'
  'existing'
  'new'
])
param azureMapsMode string = 'none'

@description('Name of the Azure Maps account, for existing or new.')
param azureMapsAccountName string = ''

@description('Subnet for VNet integration, so the map server reaches private Cosmos DB and Azure Maps. Normally SimpleChat\'s own.')
param virtualNetworkSubnetId string = ''

@description('Subnet for a private endpoint. When set, the map server is reachable only through it.')
param privateEndpointSubnetId string = ''

@description('Resource ID of the privatelink.azurewebsites.net (or sovereign equivalent) private DNS zone.')
param privateDnsZoneId string = ''

@description('Tags applied to every resource.')
param tags object = {}

var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var azureMapsDataReaderRoleId = '423170ca-a8f6-4b0f-8487-9e4eb8f49bfa'
var cosmosDataContributorRoleId = '00000000-0000-0000-0000-000000000002'
var databaseName = 'mapserver'
var usePrivateEndpoint = !empty(privateEndpointSubnetId)
var useAzureMaps = azureMapsMode != 'none'
var tenantId = tenant().tenantId
var containerOptions = cosmosThroughputMode == 'serverless' ? {} : {
  autoscaleSettings: {
    maxThroughput: cosmosMaxThroughput
  }
}
var mapContainers = [
  {
    name: 'maps'
    partitionKey: '/map_id'
  }
  {
    name: 'map_links'
    partitionKey: '/scope_key'
  }
]

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${mapServerName}-id'
  location: location
  tags: tags
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: acrName
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, acrPullRoleId)
  scope: registry
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
  }
}

resource cosmosAccount 'Microsoft.DocumentDB/databaseAccounts@2024-11-15' existing = {
  name: cosmosAccountName
}

resource database 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-11-15' = {
  parent: cosmosAccount
  name: databaseName
  properties: {
    resource: {
      id: databaseName
    }
  }
}

resource containers 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-11-15' = [for container in mapContainers: {
  parent: database
  name: container.name
  properties: {
    resource: {
      id: container.name
      partitionKey: {
        paths: [
          container.partitionKey
        ]
        kind: 'Hash'
      }
    }
    options: containerOptions
  }
}]

resource cosmosDataAccess 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-11-15' = {
  parent: cosmosAccount
  name: guid(cosmosAccount.id, identity.id, databaseName)
  properties: {
    principalId: identity.properties.principalId
    roleDefinitionId: '${cosmosAccount.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    scope: '${cosmosAccount.id}/dbs/${databaseName}'
  }
  dependsOn: [
    database
  ]
}

resource newMapsAccount 'Microsoft.Maps/accounts@2023-06-01' = if (azureMapsMode == 'new') {
  name: azureMapsAccountName
  location: location
  tags: tags
  sku: {
    name: 'G2'
  }
  kind: 'Gen2'
  properties: {
    disableLocalAuth: true
  }
}

resource existingMapsAccount 'Microsoft.Maps/accounts@2023-06-01' existing = if (azureMapsMode == 'existing') {
  name: azureMapsAccountName
}

var mapsAccountId = azureMapsMode == 'new' ? newMapsAccount.id : (azureMapsMode == 'existing' ? existingMapsAccount.id : '')
var mapsClientId = azureMapsMode == 'new' ? newMapsAccount!.properties.uniqueId : (azureMapsMode == 'existing' ? existingMapsAccount!.properties.uniqueId : '')

resource mapsReaderOnNew 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (azureMapsMode == 'new') {
  name: guid(resourceGroup().id, azureMapsAccountName, identity.id, azureMapsDataReaderRoleId)
  scope: newMapsAccount
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureMapsDataReaderRoleId)
  }
}

resource mapsReaderOnExisting 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (azureMapsMode == 'existing') {
  name: guid(resourceGroup().id, azureMapsAccountName, identity.id, azureMapsDataReaderRoleId)
  scope: existingMapsAccount
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureMapsDataReaderRoleId)
  }
}

var baseSettings = [
  {
    name: 'WEBSITES_PORT'
    value: '8080'
  }
  {
    name: 'MAP_SERVER_TENANT_ID'
    value: tenantId
  }
  {
    name: 'MAP_SERVER_AUDIENCES'
    value: 'api://${apiAppId},${apiAppId}'
  }
  {
    name: 'MAP_SERVER_REQUIRED_ROLE'
    value: 'MapServer.ActOnBehalf'
  }
  {
    name: 'MAP_SERVER_STORE'
    value: 'cosmos'
  }
  {
    name: 'MAP_SERVER_COSMOS_ENDPOINT'
    value: cosmosAccount.properties.documentEndpoint
  }
  {
    name: 'MAP_SERVER_COSMOS_DATABASE'
    value: databaseName
  }
  {
    name: 'AZURE_CLIENT_ID'
    value: identity.properties.clientId
  }
]
var callerSettings = empty(allowedCallerIds) ? [] : [
  {
    name: 'MAP_SERVER_ALLOWED_CALLER_IDS'
    value: join(allowedCallerIds, ',')
  }
]
var mapsSettings = useAzureMaps ? [
  {
    name: 'AZURE_MAPS_CLIENT_ID'
    value: mapsClientId
  }
] : []

resource mapServer 'Microsoft.Web/sites@2023-12-01' = {
  name: mapServerName
  location: location
  tags: union(tags, {
    'simplechat-component': 'map-server'
  })
  kind: 'app,linux,container'
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    serverFarmId: appServicePlanId
    httpsOnly: true
    virtualNetworkSubnetId: empty(virtualNetworkSubnetId) ? null : virtualNetworkSubnetId
    vnetRouteAllEnabled: !empty(virtualNetworkSubnetId)
    publicNetworkAccess: usePrivateEndpoint ? 'Disabled' : 'Enabled'
    siteConfig: {
      linuxFxVersion: 'DOCKER|${registry.properties.loginServer}/${containerImage}'
      acrUseManagedIdentityCreds: true
      acrUserManagedIdentityID: identity.properties.clientId
      alwaysOn: true
      ftpsState: 'Disabled'
      minTlsVersion: '1.2'
      http20Enabled: true
      healthCheckPath: '/healthz'
      appSettings: concat(baseSettings, callerSettings, mapsSettings)
    }
  }
  dependsOn: [
    acrPull
    cosmosDataAccess
    containers
  ]
}

resource privateEndpoint 'Microsoft.Network/privateEndpoints@2023-11-01' = if (usePrivateEndpoint) {
  name: '${mapServerName}-pe'
  location: location
  tags: tags
  properties: {
    subnet: {
      id: privateEndpointSubnetId
    }
    privateLinkServiceConnections: [
      {
        name: '${mapServerName}-pe'
        properties: {
          privateLinkServiceId: mapServer.id
          groupIds: [
            'sites'
          ]
        }
      }
    ]
  }
}

resource privateDnsGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-11-01' = if (usePrivateEndpoint && !empty(privateDnsZoneId)) {
  parent: privateEndpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'webapps'
        properties: {
          privateDnsZoneId: privateDnsZoneId
        }
      }
    ]
  }
}

@description('The URL SimpleChat calls. Enter it in Admin Settings > Actions > Shared map server.')
output mapServerUrl string = 'https://${mapServer.properties.defaultHostName}'

@description('The token audience SimpleChat requests. Enter it next to the URL.')
output tokenAudience string = 'api://${apiAppId}'

@description('The map server\'s managed identity.')
output identityPrincipalId string = identity.properties.principalId

@description('The Azure Maps account the map server reads tiles and lookups from, if any.')
output azureMapsAccountId string = mapsAccountId
