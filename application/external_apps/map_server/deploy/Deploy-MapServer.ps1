# Deploy-MapServer.ps1
#Requires -Version 7.0
<#
.SYNOPSIS
    Builds and deploys the SimpleChat shared map server next to an existing SimpleChat deployment.

.DESCRIPTION
    Uses the signed-in Azure CLI account. Safe to run again: existing resources are reused and updated.
    1. Reads SimpleChat's web app to find its App Service plan, managed identity and VNet integration subnet.
    2. Builds the image in SimpleChat's Azure Container Registry from a staged context that holds only the map
       server and docker-customization.
    3. Registers the map server API in Entra ID with the MapServer.ActOnBehalf app role and assigns that role to
       SimpleChat's managed identity. If the role can't be assigned, SimpleChat's identity is allowlisted instead.
    4. Deploys mapServer.bicep: the map server web app on SimpleChat's plan, its managed identity, the "mapserver"
       Cosmos DB database, and optionally an Azure Maps account for tiles and location lookups.
    5. Prints the URL and token audience to enter in SimpleChat's Admin Settings.

    Everything is deployed into SimpleChat's resource group, which must also hold its registry and Cosmos DB account.

.EXAMPLE
    ./Deploy-MapServer.ps1 -ResourceGroup my-rg -SimpleChatAppName my-simplechat -RegistryName myacr `
        -CosmosAccountName my-cosmos -AzureMapsMode new -AzureMapsAccountName my-simplechat-maps

.EXAMPLE
    # Reachable only through a private endpoint, for a deployment that uses private networking.
    ./Deploy-MapServer.ps1 -ResourceGroup my-rg -SimpleChatAppName my-simplechat -RegistryName myacr `
        -CosmosAccountName my-cosmos -PrivateEndpointSubnetId <subnet-id> -PrivateDnsZoneId <zone-id>
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ResourceGroup,
    [Parameter(Mandatory)] [string] $SimpleChatAppName,
    [Parameter(Mandatory)] [string] $RegistryName,
    [Parameter(Mandatory)] [string] $CosmosAccountName,
    [ValidatePattern('^[a-z0-9][a-z0-9-]{0,58}[a-z0-9]$')] [string] $MapServerName = '',
    [ValidateSet('none', 'existing', 'new')] [string] $AzureMapsMode = 'none',
    [string] $AzureMapsAccountName = '',
    [ValidateSet('autoscale', 'serverless')] [string] $CosmosThroughputMode = 'autoscale',
    [string] $ImageTag = (Get-Date -Format 'yyyyMMdd-HHmmss'),
    [string] $ApiAppId = '',
    [string] $VirtualNetworkSubnetId = '',
    [string] $PrivateEndpointSubnetId = '',
    [string] $PrivateDnsZoneId = '',
    [switch] $SkipBuild,
    [string] $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..\..')).Path
)

$ErrorActionPreference = 'Stop'
$RoleValue = 'MapServer.ActOnBehalf'
$ImageName = 'simplechat-map-server'
$TemplateFile = Join-Path $PSScriptRoot 'mapServer.bicep'
$AzErrorFile = New-TemporaryFile

function Invoke-AzCommand {
    param([Parameter(Mandatory)] [string[]] $Arguments, [switch] $AllowFailure)
    $output = & az @Arguments 2>$AzErrorFile.FullName
    if ($LASTEXITCODE -ne 0) {
        if ($AllowFailure) { return $null }
        $details = (Get-Content -Raw -Path $AzErrorFile.FullName -ErrorAction SilentlyContinue)
        throw "az $($Arguments[0]) $($Arguments[1]) failed: $details"
    }
    return (($output | Out-String).Trim())
}

function Invoke-AzJson {
    param([Parameter(Mandatory)] [string[]] $Arguments, [switch] $AllowFailure)
    # az is a .cmd on Windows, so JMESPath filters with parentheses get mangled; filter JSON in PowerShell instead.
    $raw = Invoke-AzCommand -Arguments ($Arguments + @('-o', 'json')) -AllowFailure:$AllowFailure
    if (-not $raw) { return $null }
    return ($raw | ConvertFrom-Json)
}

function Write-Step {
    param([string] $Message)
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Invoke-ImageBuild {
    param([string] $Image, [string] $SourceRoot)
    $staging = Join-Path ([System.IO.Path]::GetTempPath()) "map-server-build-$([guid]::NewGuid().ToString('N'))"
    $serverPath = 'application/external_apps/map_server'
    try {
        New-Item -ItemType Directory -Path (Join-Path $staging 'application/external_apps') | Out-Null
        Copy-Item -Recurse -Path (Join-Path $SourceRoot $serverPath) -Destination (Join-Path $staging $serverPath)
        Copy-Item -Recurse -Path (Join-Path $SourceRoot 'docker-customization') -Destination (Join-Path $staging 'docker-customization')
        Get-ChildItem -Path $staging -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
        Remove-Item -Recurse -Force -Path (Join-Path $staging "$serverPath/deploy") -ErrorAction SilentlyContinue

        $queued = & az acr build --registry $RegistryName --resource-group $ResourceGroup --image $Image `
            --file (Join-Path $staging "$serverPath/Dockerfile") --no-wait $staging 2>&1 | Out-String
        if ($queued -notmatch 'Queued a build with ID:\s*(\S+)') {
            throw "The image build wasn't queued: $queued"
        }
        $runId = $Matches[1]
        Write-Host "    build $runId queued"

        $deadline = (Get-Date).AddMinutes(30)
        $unreadable = 0
        while ($true) {
            Start-Sleep -Seconds 10
            $status = Invoke-AzCommand -AllowFailure -Arguments @(
                'acr', 'task', 'show-run', '--registry', $RegistryName, '--resource-group', $ResourceGroup,
                '--run-id', $runId, '--query', 'status', '-o', 'tsv')
            if (-not $status) {
                $unreadable++
                if ($unreadable -gt 15) { throw "Couldn't read the status of build $runId." }
            }
            elseif ($status -eq 'Succeeded') { break }
            elseif ($status -in @('Failed', 'Canceled', 'Error', 'Timeout')) {
                throw "Build $runId ended with status $status. See: az acr task logs --registry $RegistryName --run-id $runId"
            }
            if ((Get-Date) -gt $deadline) { throw "Build $runId didn't finish within 30 minutes." }
        }
    }
    finally {
        Remove-Item -Recurse -Force -Path $staging -ErrorAction SilentlyContinue
    }
}

try {
    if ($AzureMapsMode -ne 'none' -and -not $AzureMapsAccountName) {
        throw '-AzureMapsAccountName is required when -AzureMapsMode is existing or new.'
    }
    if ($PrivateDnsZoneId -and -not $PrivateEndpointSubnetId) {
        throw '-PrivateDnsZoneId needs -PrivateEndpointSubnetId.'
    }
    if (-not $MapServerName) {
        $MapServerName = ("$SimpleChatAppName-mapserver").ToLowerInvariant()
        if ($MapServerName.Length -gt 60) { $MapServerName = $MapServerName.Substring(0, 60).TrimEnd('-') }
    }

    Write-Step 'Reading the SimpleChat deployment'
    Invoke-AzCommand -Arguments @('account', 'show', '--query', 'tenantId', '-o', 'tsv') | Out-Null
    $simpleChat = Invoke-AzJson -Arguments @('webapp', 'show', '-n', $SimpleChatAppName, '-g', $ResourceGroup)
    $planId = $simpleChat.serverFarmId
    $simpleChatPrincipalId = $simpleChat.identity.principalId
    if (-not $simpleChatPrincipalId) {
        throw "$SimpleChatAppName has no system-assigned managed identity. SimpleChat calls the map server with it."
    }
    if (-not $VirtualNetworkSubnetId -and $simpleChat.virtualNetworkSubnetId) {
        $VirtualNetworkSubnetId = $simpleChat.virtualNetworkSubnetId
        Write-Host '    using SimpleChat''s VNet integration subnet'
    }
    Write-Host "    map server: $MapServerName"

    $image = "$ImageName`:$ImageTag"
    if ($SkipBuild) {
        Write-Step "Skipping the image build; using $image"
    }
    else {
        Write-Step "Building $image in $RegistryName"
        Invoke-ImageBuild -Image $image -SourceRoot $RepoRoot
    }

    Write-Step 'Registering the map server API'
    if (-not $ApiAppId) {
        $displayName = "SimpleChat map server ($MapServerName)"
        $existingApp = @(Invoke-AzJson -Arguments @('ad', 'app', 'list', '--display-name', $displayName))
        if ($existingApp.Count -gt 0) {
            $ApiAppId = $existingApp[0].appId
        }
        else {
            $roleFile = New-TemporaryFile
            @(@{
                    allowedMemberTypes = @('Application')
                    description        = 'Act on behalf of people when reading and writing maps.'
                    displayName        = 'Act on behalf of people'
                    id                 = [guid]::NewGuid().ToString()
                    isEnabled          = $true
                    value              = $RoleValue
                }) | ConvertTo-Json -Depth 4 -AsArray | Set-Content -Path $roleFile.FullName -Encoding utf8
            $ApiAppId = Invoke-AzCommand -Arguments @(
                'ad', 'app', 'create', '--display-name', $displayName, '--sign-in-audience', 'AzureADMyOrg',
                '--app-roles', "@$($roleFile.FullName)", '--query', 'appId', '-o', 'tsv')
            Remove-Item -Path $roleFile.FullName -Force
            Invoke-AzCommand -Arguments @('ad', 'app', 'update', '--id', $ApiAppId, '--identifier-uris', "api://$ApiAppId") | Out-Null
        }
    }
    if (-not (Invoke-AzCommand -AllowFailure -Arguments @('ad', 'sp', 'show', '--id', $ApiAppId, '--query', 'id', '-o', 'tsv'))) {
        Invoke-AzCommand -Arguments @('ad', 'sp', 'create', '--id', $ApiAppId) | Out-Null
    }
    $apiPrincipal = Invoke-AzJson -Arguments @('ad', 'sp', 'show', '--id', $ApiAppId)
    $roleId = @($apiPrincipal.appRoles | Where-Object { $_.value -eq $RoleValue })[0].id
    if (-not $roleId) { throw "The map server API has no $RoleValue app role." }

    $assignmentsUri = "https://graph.microsoft.com/v1.0/servicePrincipals/$simpleChatPrincipalId/appRoleAssignments"
    $existingGrants = Invoke-AzJson -AllowFailure -Arguments @('rest', '--method', 'GET', '--uri', $assignmentsUri)
    $assigned = @($existingGrants.value | Where-Object { $_.resourceId -eq $apiPrincipal.id -and $_.appRoleId -eq $roleId }).Count -gt 0
    if (-not $assigned) {
        $bodyFile = New-TemporaryFile
        @{ principalId = $simpleChatPrincipalId; resourceId = $apiPrincipal.id; appRoleId = $roleId } |
            ConvertTo-Json | Set-Content -Path $bodyFile.FullName -Encoding utf8
        $granted = Invoke-AzCommand -AllowFailure -Arguments @(
            'rest', '--method', 'POST', '--uri', $assignmentsUri, '--headers', 'Content-Type=application/json', '--body', "@$($bodyFile.FullName)")
        Remove-Item -Path $bodyFile.FullName -Force
        $assigned = $null -ne $granted
    }
    $allowedCallers = @()
    if (-not $assigned) {
        Write-Warning "Couldn't assign $RoleValue to SimpleChat's identity. Allowlisting its object ID instead."
        $allowedCallers = @($simpleChatPrincipalId)
    }

    Write-Step 'Deploying the map server'
    $parameters = @{
        mapServerName           = @{ value = $MapServerName }
        appServicePlanId        = @{ value = $planId }
        acrName                 = @{ value = $RegistryName }
        containerImage          = @{ value = $image }
        cosmosAccountName       = @{ value = $CosmosAccountName }
        cosmosThroughputMode    = @{ value = $CosmosThroughputMode }
        apiAppId                = @{ value = $ApiAppId }
        allowedCallerIds        = @{ value = $allowedCallers }
        azureMapsMode           = @{ value = $AzureMapsMode }
        azureMapsAccountName    = @{ value = $AzureMapsAccountName }
        virtualNetworkSubnetId  = @{ value = $VirtualNetworkSubnetId }
        privateEndpointSubnetId = @{ value = $PrivateEndpointSubnetId }
        privateDnsZoneId        = @{ value = $PrivateDnsZoneId }
    }
    $parameterFile = New-TemporaryFile
    @{
        '$schema'      = 'https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'
        contentVersion = '1.0.0.0'
        parameters     = $parameters
    } | ConvertTo-Json -Depth 6 | Set-Content -Path $parameterFile.FullName -Encoding utf8
    try {
        $deployment = Invoke-AzJson -Arguments @(
            'deployment', 'group', 'create', '-g', $ResourceGroup, '-n', "simplechat-map-server-$ImageTag",
            '--template-file', $TemplateFile, '--parameters', "@$($parameterFile.FullName)")
    }
    finally {
        Remove-Item -Path $parameterFile.FullName -Force -ErrorAction SilentlyContinue
    }
    $outputs = $deployment.properties.outputs

    Write-Step 'Done'
    Write-Host "    Map server URL:      $($outputs.mapServerUrl.value)"
    Write-Host "    Token audience:      $($outputs.tokenAudience.value)"
    Write-Host "    Caller check:        $(if ($allowedCallers) { 'object ID allowlist' } else { "app role $RoleValue" })"
    Write-Host "    Health check:        $($outputs.mapServerUrl.value)/healthz"
    Write-Host ''
    Write-Host '    In SimpleChat, open Admin Settings > Actions > Shared map server, turn it on, and enter the URL and'
    Write-Host '    token audience. Then set an Azure Maps action''s map source to "SimpleChat shared map server".'
    if ($AzureMapsMode -eq 'none') {
        Write-Host '    No Azure Maps account was given, so shared maps draw their features on a black background.'
    }
}
finally {
    Remove-Item -Path $AzErrorFile.FullName -Force -ErrorAction SilentlyContinue
}
