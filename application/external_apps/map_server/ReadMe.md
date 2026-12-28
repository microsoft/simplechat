# SimpleChat Shared Map Server

The shared map server keeps the maps that the Azure Maps action draws when its **Map source** is
**SimpleChat shared map server**. Each map belongs to a person or a group. It persists, grows in phases, keeps every
version, and the chat shows a change card for each update and a live map panel.

It's a small FastAPI service with a Cosmos DB store, Entra ID app-role authentication and an Azure Maps tile proxy.
It also answers location lookups (places, addresses, nearby places, routes, reachable areas and time zones) for
actions that turn them on. From `0.4.0` a map can also hold imagery layers and a choice of basemap; see
[MAP_RASTER_LAYERS.md](../../../docs/explanation/features/MAP_RASTER_LAYERS.md). From `0.11.0` it can also hold data layers, which
draw uploaded map files; see [MAP_DATA_LAYERS.md](../../../docs/explanation/features/MAP_DATA_LAYERS.md). From `0.12.0`
an imagery layer can be an uploaded GeoTIFF; see [GEOTIFF_SUPPORT.md](../../../docs/explanation/features/GEOTIFF_SUPPORT.md).
From `0.13.0` live events and exported files name no layer, because not everyone who can open a map may see each one.
From `0.14.0` a data layer can be a GeoJSON file an agent saved in a conversation.
SimpleChat is its only caller.

The full design, API and configuration are in
[SHARED_MAP_SERVER_DESIGN.md](../../../docs/explanation/features/SHARED_MAP_SERVER_DESIGN.md).

## Deploy it

You need PowerShell 7, the Azure CLI signed in to the subscription, and an existing SimpleChat deployment whose
resource group holds its container registry and Cosmos DB account.

```powershell
./application/external_apps/map_server/deploy/Deploy-MapServer.ps1 -ResourceGroup <rg> `
    -SimpleChatAppName <simplechat web app> -RegistryName <acr> -CosmosAccountName <cosmos> `
    -AzureMapsMode new -AzureMapsAccountName <new maps account>
```

- `-AzureMapsMode` is `none` (features on a black background, and no location lookups), `existing` or `new`.
- `-PrivateEndpointSubnetId` and `-PrivateDnsZoneId` make it reachable only through a private endpoint.
- The script can be run again safely. Run `Get-Help ./Deploy-MapServer.ps1 -Full` for every parameter.

The script builds the image in your registry, registers the map server's API with the `MapServer.ActOnBehalf` app
role for SimpleChat's managed identity, and deploys `deploy/mapServer.bicep`: a container web app on SimpleChat's
App Service plan, its managed identity, the `mapserver` database in SimpleChat's Cosmos DB account, and Azure Maps
access for tiles and lookups. The identity needs only **Azure Maps Data Reader**, which covers both.

## Upgrade it

Run the deploy script again, and upgrade the map server before SimpleChat. Version 0.3.0 adds what SimpleChat 1.0.367
needs to open maps from Documents. With an older map server, maps still work in conversations, and opening one from
Documents says that the map server needs an update. Version 0.9.0 adds the export that SimpleChat 1.0.449 downloads maps
with.

## Turn it on in SimpleChat

1. The script prints a URL and a token audience. In SimpleChat, open **Admin Settings**, **Actions**,
   **Shared Map Server**, turn it on and enter both. Shared maps stay off until both are set.
2. In an Azure Maps action, choose **SimpleChat shared map server** as the map source. No key is needed.
3. Use **Test connection** on the action to check that SimpleChat reaches the map server.

## Run it locally

```powershell
cd application\external_apps\map_server
python -m pip install -r requirements.txt
$env:MAP_SERVER_STORE = 'memory'
$env:MAP_SERVER_LOCAL_DEV_KEY = [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }))
python -m mapserver
```

The server listens on `http://127.0.0.1:8080` and takes the developer key as its bearer token. The developer key is
accepted only with the in-memory store.

## Tests

- `functional_tests/test_map_server_api.py` and `functional_tests/test_map_server_storage_tiles_events.py` cover the
  server itself, and `functional_tests/test_map_server_layers.py` its imagery layers and basemaps.
- `functional_tests/test_shared_map_export.py` covers GeoJSON and KML export, through the server and SimpleChat's route.
- `functional_tests/test_map_layer_contract.py` checks what a layer may hold. `mapserver/map_layer_contract.py` is also in
  `application/single_app`: change both together.
- `functional_tests/test_map_restore_and_undo.py` covers restoring a version and undoing a change, and
  `functional_tests/test_map_history_access.py` who may.
- `functional_tests/test_map_assist.py` runs Ask AI on a map against the server, with scripted model replies.
- `functional_tests/test_map_operations.py` checks the operations of `POST /v1/maps/{id}:apply`. `mapserver/map_operations.py`
  is also in `application/single_app`: change both together.
- `functional_tests/test_shared_map_server_integration.py` runs the Azure Maps action against the server.
- `functional_tests/test_azure_maps_location_services.py` runs the lookups through it.
