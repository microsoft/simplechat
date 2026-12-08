# Colocated Redis and Custom Redis Connections: Specification

## Status and Version

- Status: **Draft for review.** Planning only; no application, UI, or deployer code has changed.
- Date: 2026-12-08.
- Baseline application version: **1.0.105**, from `application/single_app/config.py`.
- Baseline deployer version: **1.0.44**, from `deployers/version.txt`.
- Implemented in version: not yet implemented. Each implementation phase in
  [COLOCATED_REDIS_PLAN.md](./COLOCATED_REDIS_PLAN.md) bumps the application version, and the
  deployer version where deployers change.
- Working branch: `feature/colocated-redis`, created from `origin/Development` at
  `1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e`.
- Tracking: [issue #2145](https://github.com/microsoft/simplechat/issues/2145).
- Review: the decisions still open are listed under
  [Decisions to confirm in review](./COLOCATED_REDIS_PLAN.md#decisions-to-confirm-in-review)
  in the plan.
- Related: [Azure Managed Redis support](./AZURE_MANAGED_REDIS_SUPPORT.md),
  [Redis Explorer](./REDIS_EXPLORER.md), and the shared CA bundle registry described in
  [Custom Endpoints: Per-Model Routing](./CUSTOM_ENDPOINTS_PER_MODEL_ROUTING_SPEC.md).

## Problem

SimpleChat uses Redis so that several app instances and workers behave as one. Redis holds
Flask sessions, the app settings cache, shared caches, conversation and document-access caches,
stream replay, and per-user kernel state. Without Redis, each worker keeps its own state, which
only works for a single instance.

Today SimpleChat can connect only to Azure Cache for Redis or Azure Managed Redis. Some
environments have neither service authorized, including deployments in Azure Government Secret
and Top Secret. Those deployments cannot scale past one instance safely.

## Goals

1. Ship a SimpleChat-built, hardened Redis 8 container image, **colocated Redis**, that customers
   build in their own Azure Container Registry and run in their own boundary.
2. Run that container standalone on Azure Container Apps, Azure Container Instances, or a Linux
   VM, and evaluate App Service through a time-boxed tunnel spike.
3. Add a **Custom Redis** connection type to SimpleChat that connects to any self-managed Redis
   endpoint, including the colocated container, over verified TLS.
4. Support Custom Redis in the v1 and v2 admin settings, the connection test, Redis monitoring,
   and the Redis Explorer.
5. Let the Bicep/azd, Terraform, and Azure CLI deployers build, deploy, and configure the
   container end to end.
6. Work in Azure Commercial, Azure Government, Azure Government Secret, and Azure Government
   Top Secret, without hard-coded cloud DNS suffixes and without pulling images from Docker Hub
   at runtime.

## Non-goals

- Redis high availability: replication, Sentinel, and Redis Cluster are out of scope. The
  container runs as a single instance and holds only rebuildable state.
- Persistence: RDB and AOF stay disabled.
- A sidecar Redis inside SimpleChat's own App Service. Each scaled-out instance would get a
  separate Redis, which defeats the purpose.
- Changing how SimpleChat connects to Azure Cache for Redis or Azure Managed Redis.
- Building or certifying a FIPS 140-validated Redis image. See [FIPS](#fips).
- Mutual TLS with client certificates. The server is configured so a later phase can add it.

## Terminology

| Term | Meaning |
| --- | --- |
| Colocated Redis | The SimpleChat-built Redis container image and its deployment, running in the same customer boundary and network as SimpleChat. |
| Custom Redis | The new `redis_service_type` value `custom_redis`, used to connect SimpleChat to any self-managed Redis endpoint. Colocated Redis is one such endpoint. |
| Redis host | The Azure service that runs the colocated container: Container Apps, Container Instances, a VM, or App Service in the spike. |
| Redis ACL user | The Redis 6+ access-control user SimpleChat authenticates as. The colocated image disables the built-in `default` user. |
| Spike | A short prototype, capped at a fixed number of working days, that answers one feasibility question. Its code is thrown away; its output is a go or no-go decision backed by measurements. |

## Confirmed decisions

These were confirmed by the product owner while planning issue #2145.

| ID | Decision | Rationale |
| --- | --- | --- |
| D1 | Clouds in scope: Commercial, Government, Secret, and Top Secret. | The feature exists for environments without an authorized Azure Redis service. |
| D2 | Redis runs as a **standalone** container. No per-instance sidecar. | A sidecar gives every App Service instance its own Redis and breaks shared sessions and cache coherence. |
| D3 | Image: a custom Dockerfile built **from the official Docker Hub `redis` 8.x image**. | Reuses the upstream build, including TLS support, while SimpleChat owns the hardening. Redis 8 is offered under RSALv2, SSPLv1, or AGPLv3; the project uses it unmodified under AGPLv3. |
| D4 | Data is **ephemeral**. | Cosmos DB is the system of record. Redis holds sessions, caches, and short-lived state that SimpleChat can rebuild or re-establish. |
| D5 | **TLS everywhere**, including between processes on the same host. No plaintext listener. | Encryption in transit for every Redis hop. |
| D6 | Deployers in scope: Bicep with azd, Terraform, and Azure CLI. | Parity across the supported deployment paths. |
| D7 | Hosts: Container Apps, Container Instances, and a Linux VM are supported. App Service is a time-boxed WebSocket-tunnel **spike**. | App Service accepts only HTTP(S) and WebSocket traffic, so Redis cannot listen on it directly. |
| D8 | The admin sets the port SimpleChat connects to. The container listens on 6379 by default. | Hosts differ in which ports they can expose. |

## Architecture overview

```text
 SimpleChat App Service (VNet-integrated)
   create_redis_client(service_type=custom_redis)
     TLS, hostname verification, ACL user + password from Key Vault
                    |
                    | TLS over the VNet to redis.<private zone>:<port>
                    v
 +-------------------------------------------------------------------+
 | Redis host, one of:                                                |
 |   Container Apps  - internal environment, TCP ingress, 1 replica   |
 |   Container Inst. - container group in a delegated subnet          |
 |   Linux VM        - Docker or Podman under systemd, static IP      |
 |   App Service     - spike only: Redis inside a WebSocket tunnel    |
 |                                                                   |
 |  colocated Redis image (from the customer ACR, pinned by digest)   |
 |    port 0, tls-port 6379, default user off, aclfile, no persistence|
 +-------------------------------------------------------------------+
        ^ image pull: user-assigned identity with AcrPull
        ^ secrets: Key Vault (password, TLS certificate)
```

SimpleChat's existing fallbacks still apply. If Redis is unreachable at startup, sessions fall
back to the filesystem and caches fall back to Cosmos DB or local memory, as they do for Azure
Redis today. See `configure_sessions()` in `application/single_app/app.py` and the cache
initialization in `application/single_app/app_settings_cache.py`.

## Container image specification

### Location and files

The image lives beside the existing companion container in `application/external_apps/`:

```text
application/external_apps/colocated_redis/
  Dockerfile
  docker-entrypoint-wrapper.sh   # renders config and ACLs, then runs the upstream entrypoint
  healthcheck.sh                 # TLS PING used by exec probes and Docker HEALTHCHECK
  redis.conf.template
  ReadMe.md                      # build, run, and environment contract
```

### Dockerfile requirements

- The base image is a build argument, `REDIS_BASE_IMAGE`, defaulting to an official
  `redis:8.x-trixie` tag **pinned by digest**. Secret and Top Secret builds point it at a copy
  imported into the customer ACR.
- Do not use moving tags. `8-bookworm` and `bookworm` resolve to Redis 8.2.x rather than the
  newest 8.x ([official image tags](https://github.com/docker-library/official-images/blob/master/library/redis)).
- Build only with `az acr build` or an equivalent ACR task. Never pull from Docker Hub at
  runtime.
- Remove or disable the bundled Redis modules. The upstream entrypoint auto-loads modules from
  `/usr/local/lib/redis/modules/` on amd64 and arm64, and SimpleChat uses none of them.
- Keep the upstream `docker-entrypoint.sh`. It starts as root and drops to the `redis` user
  (uid 999) with `setpriv`.
- `EXPOSE 6379` and set the entrypoint to `docker-entrypoint-wrapper.sh`.

### Environment contract

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `REDIS_PASSWORD_FILE` or `REDIS_PASSWORD` | Yes | None | Password for the ACL user. Prefer the file form. |
| `REDIS_PASSWORD_PREVIOUS_FILE` or `REDIS_PASSWORD_PREVIOUS` | No | None | A second accepted password, used only during rotation. |
| `REDIS_USERNAME` | No | `simplechat` | ACL user name. |
| `REDIS_TLS_PEM_FILE` | One TLS form | None | One PEM file holding the certificate chain and private key, such as a Key Vault certificate secret with PEM content type. |
| `REDIS_TLS_CERT_FILE` and `REDIS_TLS_KEY_FILE` | One TLS form | None | Separate certificate-chain and key files. |
| `REDIS_TLS_PORT` | No | `6379` | TLS listening port. On Container Instances this must equal the exposed port. |
| `REDIS_TLS_PROTOCOLS` | No | `TLSv1.2 TLSv1.3` | Redis `tls-protocols`. |
| `REDIS_BIND` | No | `0.0.0.0` | Redis `bind`. The App Service spike uses `127.0.0.1`. |
| `REDIS_MAXMEMORY` | Yes | None | Memory cap such as `768mb`. Deployers set about 75% of the host memory. |
| `REDIS_MAXMEMORY_POLICY` | No | `volatile-lru` | Eviction policy. Matches the Azure Cache for Redis default. |

The wrapper **fails closed**. It exits non-zero, without starting a plaintext listener, when the
password or TLS material is missing, unreadable, or malformed.

### Wrapper entrypoint behavior

1. Never print secret values, and never trace the script with `set -x`.
2. Copy TLS material and passwords to a private tmpfs directory, `/run/colocated-redis/`. Make
   the files owned by uid 999 with mode `0400`, because Container Apps and Container Instances
   mount secret files with an ownership the `redis` user may not be able to read. If the
   container starts as non-root, skip `chown` and fail with a clear message when a file is
   unreadable.
3. Split a combined PEM into certificate-chain and key files.
4. Write `users.acl` with SHA-256 password hashes (`#<hex>`). Never write plaintext passwords
   to the ACL file.
5. Render `redis.conf` from the template.
6. Run `exec docker-entrypoint.sh redis-server /run/colocated-redis/redis.conf`.

### Hardened configuration

The official image is not safe as a network listener by default. Its build turns
`protected-mode` off, it binds all interfaces when no config is given, and the built-in
`default` user is `nopass`. Redis also defaults `tls-auth-clients` to `yes`, which requires a
client certificate. Sources: the
[docker-library Dockerfile](https://github.com/redis/docker-library-redis/blob/v8.12.2/debian/Dockerfile),
[Redis ACL documentation](https://redis.io/docs/latest/operate/oss_and_stack/management/security/acl/),
and the [Redis 8.12.2 `redis.conf`](https://github.com/redis/redis/blob/8.12.2/redis.conf).

| Directive | Value | Why |
| --- | --- | --- |
| `port` | `0` | Disables the plaintext listener (D5). |
| `tls-port` | `${REDIS_TLS_PORT}` | TLS-only listener. |
| `tls-cert-file`, `tls-key-file` | Files under `/run/colocated-redis/tls/` | Server certificate. |
| `tls-auth-clients` | `no` | Password and ACL authentication. Client certificates are neither required nor accepted. |
| `tls-protocols` | `${REDIS_TLS_PROTOCOLS}` | TLS 1.2 and 1.3 by default. |
| `bind` | `${REDIS_BIND}` | Explicit bind. |
| `protected-mode` | `yes` | Defense in depth. |
| `aclfile` | `/run/colocated-redis/users.acl` | ACL users. `requirepass` is ignored once an ACL file is used. |
| `save` | `""` | No RDB snapshots (D4). |
| `appendonly` | `no` | No AOF (D4). |
| `maxmemory` | `${REDIS_MAXMEMORY}` | Bounded memory. |
| `maxmemory-policy` | `${REDIS_MAXMEMORY_POLICY}` | `volatile-lru` evicts only keys that have a TTL. |
| `tcp-keepalive` | `60` | Keeps connections alive through L4 proxies and load balancers. |
| `enable-debug-command`, `enable-module-command`, `enable-protected-configs` | `no` | Closes administrative attack surface. |
| `logfile` | `""` | Logs to stdout for the host's log pipeline. |

### ACL design

```text
user default off
user simplechat on #<sha256(password)> [#<sha256(previous)>] ~* &* -@all <allowlist>
```

The allowlist is deny-by-default and derived from what SimpleChat actually issues today:

| Caller | Commands |
| --- | --- |
| Connection | `AUTH`, `HELLO`, `PING`, `CLIENT SETINFO` (redis-py sends it on connect) |
| Sessions: SimpleChat's merging interface over Flask-Session 0.8.0 (`functions_session_store.py`) | `GET`, `SET` with `EX`, `DEL`, `EXPIRE`, and the optimistic transaction `WATCH`, `MULTI`, `EXEC`, `UNWATCH`, `DISCARD` |
| App cache, shared cache, conversation cache, document access index, kernel state | `GET`, `SET`, `SETEX`, `SETNX`, `INCR`, `EXPIRE`, `DEL`, `RPUSH`, `LRANGE` |
| Stream replay Lua script (`app_settings_cache.py`) | `EVAL`, plus the script's own `GET`, `RPUSH`, `EXPIRE`, `SET` |
| Admin connection test | `SET` with `EX`, `GET` |
| Redis monitoring and Redis Explorer (`functions_redis_monitoring.py`) | `INFO`, `SCAN`, `TYPE`, `TTL`, `MEMORY USAGE`, and the value reads `GET`, `HSCAN`, `LRANGE`, `SSCAN`, `ZRANGE`, `XRANGE` |

`FLUSHALL`, `FLUSHDB`, `KEYS`, `CONFIG`, `DEBUG`, `MODULE`, `ACL`, `SHUTDOWN`, replication, and
persistence commands stay denied. Phase 1 ends with a contract test that runs SimpleChat's
Redis functional suite and the Redis Explorer against the container. Any `NOPERM` reply means
the allowlist is missing a command and gets fixed in the image, not by widening to `+@all`.

### Health check

`healthcheck.sh` runs `redis-cli --tls -p "$REDIS_TLS_PORT" PING` with the ACL user. The
password reaches `redis-cli` through the `REDISCLI_AUTH` environment variable, never as a
command-line argument. It serves as:

- the Container Instances exec liveness and readiness probe, since Container Instances has no
  TCP probe;
- the Docker `HEALTHCHECK` on the VM host.

Container Apps uses its native TCP probe on the target port.

### Supply chain

- Import the base image into the customer ACR (`az acr import`), then build `FROM` that copy.
- Tag the colocated image with the SimpleChat version and deploy it **by digest**.
- Scan the image in the customer's pipeline, for example with Microsoft Defender for
  Containers, before it is promoted.
- Redis shipped security fixes on 2026-12-08 in 8.12.2, including an ACL fix
  ([release notes](https://github.com/redis/redis/releases/tag/8.12.2)). Re-pin the base digest
  whenever upstream ships a security release.

## Hosting targets

### Port behavior by host

| Host | SimpleChat connects to | Port constraint |
| --- | --- | --- |
| Container Apps | The environment's internal load balancer on the TCP `exposedPort` | `exposedPort` can be 1-65535 except 80 and 443, must be unique in the environment, and 36985 is reserved ([ingress](https://learn.microsoft.com/azure/container-apps/ingress-overview)). `targetPort` is 6379. |
| Container Instances | The group's private IP on the listening port | No port remapping, so `REDIS_TLS_PORT` must equal the exposed port. Ports 20000-30000 and 49152-65534 are among the reserved ranges ([FAQ](https://learn.microsoft.com/azure/container-instances/container-instances-faq)). |
| Linux VM | The VM's static private IP on a host port | Docker `-p` can remap a host port to 6379. |
| App Service (spike) | The app's HTTPS host on 443, through a WebSocket tunnel | App Service routes only HTTP(S) and WebSocket traffic to a single container port ([custom containers](https://learn.microsoft.com/azure/app-service/configure-custom-container)). |

### Azure Container Apps

- **Environment:** a workload-profiles environment with `internal: true` and a dedicated
  subnet of at least `/27`, delegated to `Microsoft.App/environments`
  ([networking](https://learn.microsoft.com/azure/container-apps/networking)).
- **Ingress:** `transport: tcp`, `external: true`, `targetPort: 6379`, and `exposedPort` set to
  the admin-chosen port. In an internal environment, `external: true` publishes the app on the
  internal load balancer, not on the internet. App-level `internal` ingress would hide it from
  the rest of the VNet ([ingress](https://learn.microsoft.com/azure/container-apps/ingress-overview)).
- **Replicas:** single-revision mode with `minReplicas: 1` and `maxReplicas: 1`. During a
  revision update the new replica starts empty while the old one keeps serving, and traffic
  moves once the new replica is ready ([revisions](https://learn.microsoft.com/azure/container-apps/revisions)).
  Expect a cold cache and lost sessions after each update.
- **Probes:** TCP startup, readiness, and liveness probes on 6379. A TCP probe only opens a
  connection, so a TLS-only port works ([health probes](https://learn.microsoft.com/azure/container-apps/health-probes)).
- **Secrets:** Key Vault references through a user-assigned identity with **Key Vault Secrets
  User**, mounted as files with a volume of type `Secret`
  ([manage secrets](https://learn.microsoft.com/azure/container-apps/manage-secrets)). Store
  the TLS material as a PEM secret, because a Key Vault certificate referenced this way can
  arrive as base64 PFX.
- **Image pull:** the same user-assigned identity with `AcrPull`. The registry must allow
  ARM-audience tokens ([managed identity image pull](https://learn.microsoft.com/azure/container-apps/managed-identity-image-pull)).
- **DNS and TLS:** binding a custom domain to a TCP app fails with
  `ContainerAppInvalidIngressCustomDomainForTcpApp`
  ([GitHub issue #1464](https://github.com/microsoft/azure-container-apps/issues/1464)), and a
  Container Apps engineer stated that managed certificates apply only to HTTP ingress
  ([GitHub issue #1170](https://github.com/microsoft/azure-container-apps/issues/1170)). Redis
  presents its own certificate end to end.
  SimpleChat connects either to the app's environment FQDN, which needs a private DNS zone for
  the environment's default domain ([private DNS](https://learn.microsoft.com/azure/container-apps/vnet-custom)),
  or to a deployer-created private DNS name that points at the environment's static IP. Phase 0
  validates the second option.
- **NSG:** allow the App Service integration subnet to reach the exposed port and
  `30000-32767` ([firewall integration](https://learn.microsoft.com/azure/container-apps/firewall-integration)).
- **Clouds:** Container Apps has no row in the
  [Azure Government GA roadmap](https://learn.microsoft.com/azure/azure-government/documentation-government-product-roadmap).
  It is in FedRAMP High and IL2 audit scope only, with IL4, IL5, and IL6 blank
  ([audit scope](https://learn.microsoft.com/azure/azure-government/compliance/azure-services-in-fedramp-auditscope)).
  Workload-profile environments also have outbound dependencies on Microsoft Container
  Registry and Front Door service tags. Treat Container Apps as a Commercial host, and a
  Government host only where the customer's authorization covers it.

### Azure Container Instances

- **Network:** a container group with a private IP and no public IP, in a subnet of at least
  `/24` delegated to `Microsoft.ContainerInstance/containerGroups`. Microsoft reports "subnet
  full" deployment failures on smaller subnets
  ([virtual network concepts](https://learn.microsoft.com/azure/container-instances/container-instances-virtual-network-concepts)).
- **Address stability:** a private IP *can change* when the group restarts, stops and starts,
  or is deleted. In-place liveness restarts keep it
  ([overview](https://learn.microsoft.com/azure/container-instances/container-instances-overview),
  [liveness probes](https://learn.microsoft.com/azure/container-instances/container-instances-liveness-probe)).
  Microsoft documents no way to reserve a group's private IP.
- **Naming:** a CNAME cannot hide an IP change, because a group in a VNet has no
  platform-managed name for the CNAME to point at.
  - App Service always has its `azurewebsites.net` name, and Azure manages the private DNS
    record behind its private endpoint.
  - Container Instances offers a DNS name label only with a public IP. It lists "Public IP or
    DNS label" as unsupported for groups in a VNet
    ([virtual network concepts](https://learn.microsoft.com/azure/container-instances/container-instances-virtual-network-concepts)).
  - Private DNS auto-registration covers only virtual machines
    ([auto-registration](https://learn.microsoft.com/azure/dns/private-dns-autoregistration)).

  SimpleChat therefore connects to a private DNS A record that the deployer writes, never to the
  IP. A documented refresh step (`Update-ColocatedRedisDns.ps1`) re-points the record after an
  IP change.
- **Fixed-address options:**
  - An internal Standard Load Balancer can front the group
    ([virtual network concepts](https://learn.microsoft.com/azure/container-instances/container-instances-virtual-network-concepts)),
    but its backend pool lists the group's IP and needs the same update.
  - NGroups can associate the container groups it manages with a load balancer, but it requires
    a preview API and feature registration
    ([NGroups](https://learn.microsoft.com/azure/container-instances/container-instance-ngroups/container-instances-about-ngroups)).

  Phase 0 chooses between automating the record update and these options.
- **Secrets:** Container Instances has no Key Vault references. Deployers read the secrets at
  deployment time, for example with a Bicep `getSecret()` into a `@secure()` module parameter,
  and pass them as a tmpfs secret volume or `secureValue` environment variables
  ([secret volumes](https://learn.microsoft.com/azure/container-instances/container-instances-volume-secret)).
  Rotation requires redeployment.
- **Image pull:** a **user-assigned** identity with `AcrPull`. System-assigned identity is not
  supported for ACR pull, and the ACR private endpoint must use a different subnet than the
  delegated one ([ACR with managed identity](https://learn.microsoft.com/azure/container-instances/using-azure-container-registry-mi)).
- **Probes:** exec probes only, with no TCP probe, using `healthcheck.sh`.
- **Availability:** a group is zonal in one zone you choose, not zone-redundant.
- **Clouds:** GA in Azure Government across FedRAMP High, IL4, IL5, and IL6 (Secret), per the
  Government roadmap. Virtual Network NAT is "awaiting review" at IL6. The colocated container
  needs no outbound internet access, but Phase 0 confirms that image pulls from a private ACR
  work there.

### Linux VM

- **Image:** a customer-approved Linux image (Ubuntu, RHEL, or Azure Linux) with Docker or
  Podman. Marketplace availability differs by cloud, so the image is a parameter.
- **Bootstrap:** cloud-init installs a systemd unit and a start script. Custom data is limited to
  64 KB and must not contain secrets ([custom data](https://learn.microsoft.com/azure/virtual-machines/custom-data)).
- **Start script:**
  1. Signs in with the VM's managed identity (`az login --identity`).
  2. Reads the password and TLS PEM from Key Vault into a `0700` tmpfs directory.
  3. Signs in to ACR (`az acr login`; there is no `--identity` flag, so `az login --identity`
     comes first) ([ACR with managed identity](https://learn.microsoft.com/azure/container-registry/container-registry-authentication-managed-identity)).
  4. Pulls the image by digest.
  5. Runs it with a read-only root filesystem, tmpfs mounts, and `--cap-drop ALL`, adding back
     only the capabilities the upstream entrypoint needs to drop privileges.
- **Network:** a NIC with a static private IP, no public IP, and an NSG that allows only the App
  Service integration subnet on the Redis port.
- **Operations:** OS patching is the customer's responsibility, for example through Azure Update
  Manager. Systemd restarts the container on failure.
- **Clouds:** the Azure Government roadmap lists VMs as available through IL6 (Secret).
  Microsoft doesn't publish Top Secret availability, so confirm it, and the VM image, with the
  account team.

### App Service WebSocket tunnel (spike only)

App Service front ends terminate TLS and forward only HTTP(S) and WebSocket requests to one
container port, while Redis uses its own TCP protocol. Reaching Redis on App Service therefore
means tunneling the Redis connection through a WebSocket on port 443, with a bridge program at
each end:

```text
SimpleChat's Redis client
  → bridge client, inside SimpleChat's container
  → wss://<redis-app-host>:443, through the App Service front end
  → bridge server, in the Redis app's container
  → Redis on 127.0.0.1, still using TLS
```

The spike, time-boxed to three working days (plan task 0.6), decides whether this is worth
supporting.

- **Server side:** an App Service (Linux, custom container) runs the colocated image with Redis
  bound to `127.0.0.1` over TLS, plus a WebSocket-to-TCP bridge on port 8080. Candidates are
  wstunnel (BSD-3-Clause) and chisel (MIT). The app runs as a single instance with WebSockets
  enabled.
- **Client side:** sidecars are not available in national clouds ("national clouds may not be
  supported yet", [sidecars](https://learn.microsoft.com/azure/app-service/overview-sidecar)), so
  the client must run inside SimpleChat. The spike compares an in-process redis-py transport
  with a bridge client run as a child process of SimpleChat's own container.
- **TLS:** App Service end-to-end TLS encrypts only the front-end-to-worker hop
  ([TLS overview](https://learn.microsoft.com/azure/app-service/overview-tls#end-to-end-tls-encryption)).
  To satisfy D5, Redis TLS runs *inside* the tunnel, so the outer `wss://` and the inner Redis
  TLS are independent.
- **Known hazards:**
  - An expected idle timeout of about four minutes, the Azure Load Balancer default.
  - Long-lived connections that platform maintenance can drop.
  - Instances that can change without a scale operation.
  - Added latency and a new runtime dependency.
  - A larger authorization boundary.
- **Exit criteria:** all must hold, or App Service is dropped as a host and the reason is
  documented.
  1. The Redis functional suite and the Redis Explorer pass through the tunnel with TLS
     hostname verification on.
  2. Added p95 latency for `GET` and `SET` is at most 10 ms over a direct Container Apps
     connection in the same region.
  3. The connection recovers automatically after a 30-minute idle period and after a dropped
     tunnel connection, without a SimpleChat restart.
  4. A security review accepts the bridge component and its supply chain.

### Recommended host by cloud

| Cloud | Recommended | Also supported | Notes |
| --- | --- | --- | --- |
| Commercial | Container Apps | Container Instances, VM | Container Apps gives managed restarts, Key Vault references, and stable addressing. |
| Government | Container Instances | VM; Container Apps only where authorized | Container Apps is not on the Government GA roadmap. |
| Secret | VM | Container Instances | Container Instances is GA at IL6, but its IP can change on restart. |
| Top Secret | VM | Container Instances, if available | Microsoft Learn publishes no per-service Top Secret availability. Confirm with the account team. |

Confirm these defaults during review. Secret and Top Secret availability must be validated
with the Microsoft account team for every deployment
([compare Azure Government](https://learn.microsoft.com/azure/azure-government/compare-azure-government-global-azure)).

## SimpleChat backend specification

### Service type

`application/single_app/functions_redis_client.py` gains
`SERVICE_TYPE_CUSTOM_REDIS = 'custom_redis'`, which is added to `SUPPORTED_SERVICE_TYPES`.

- **Explicit only.** Host-name detection never produces `custom_redis`. `auto` with an
  unrecognized host keeps resolving to Azure Cache for Redis, so existing deployments are
  unchanged.
- **Port.** `resolve_redis_port()` returns 6379 for `custom_redis` when `redis_port` is blank.
  The existing override still wins.
- **Authentication.** `key` and `key_vault` are allowed. `managed_identity` is rejected with a
  `ValueError` in the factory, on save, and in the connection test, because a self-managed Redis
  has no Microsoft Entra integration. The Entra-only helpers, `get_redis_credential_provider()`
  and the `config.py` helper `get_redis_cache_infrastructure_endpoint()`, are never called for
  `custom_redis`.

### Client construction

For `custom_redis`, `create_redis_client()` builds:

```python
Redis(
    host=host,
    port=port,                      # 6379 unless redis_port is set
    db=0,
    ssl=True,
    ssl_cert_reqs='required',
    ssl_check_hostname=True,        # explicit: redis-py 5.3.1 defaults this to False
    ssl_ca_data=ca_pem_or_none,     # adds a private CA to the default trust store
    username=acl_username_or_none,
    password=resolved_password,
    socket_keepalive=True,
    health_check_interval=30,
    **redis_kwargs,                 # callers still pass timeouts
)
```

- The pinned `redis==5.3.1` already accepts every parameter above, so no dependency change is
  needed. Its `ssl_check_hostname` defaults to `False`; redis-py changed the default to `True`
  only in 6.0.0 ([v6.0.0 release](https://github.com/redis/redis-py/releases/tag/v6.0.0)).
- `ssl_ca_data` **adds** trust; it does not replace the system trust store. It cannot be used to
  pin trust to one CA. The SimpleChat container already trusts any certificate placed in
  `docker-customization/custom-ca-certificates/`, so a CA source is needed mainly for native
  Python deployments.
- `redis_url` must be the DNS name in the server certificate's SAN. An IP literal works only if
  the certificate has a matching IP SAN, and the admin UI warns about it.
- Flask-Session 0.8.0 accepts the resulting `redis.Redis` instance
  ([Flask-Session source](https://github.com/pallets-eco/flask-session/blob/0.8.0/src/flask_session/redis/redis.py)).
  SimpleChat's merging session interface in `functions_session_store.py` adds a
  `WATCH`/`MULTI`/`EXEC` transaction on top, which the ACL must allow.

### Trusted CA sources

| `redis_tls_ca_source` | Trust used | Typical use |
| --- | --- | --- |
| `system` (default) | The runtime's trust store, including CAs built into the SimpleChat image | Container deployments whose customer root CA is already in the image |
| `ca_bundle` | The default trust store plus a bundle from the shared CA bundle registry (`model_endpoint_ca_bundles.py`) | Admin-managed private CAs, and native Python deployments |
| `key_vault` | The default trust store plus a PEM read from a Key Vault secret | Deployer automation, such as a deployer-generated certificate |

The registry is reused rather than duplicated. Its reference inventory, currently `_endpoints()`
in `CABundleRegistry`, must also count the Redis selection in the global settings document, so a
bundle in use by Redis cannot be deleted. The Redis picker reads the admin-only
`GET /api/model-ca-bundles`. Renaming the registry's model-specific routes is out of scope.

### Settings keys

Existing keys keep their meaning. New keys default so existing documents need no migration.

| Key | Status | Default | Applies to | Validation |
| --- | --- | --- | --- | --- |
| `redis_service_type` | Changed | `auto` | All | Adds `custom_redis`. |
| `redis_port` | Unchanged | Blank | All | 1-65535 or blank. Blank means 6379 for Custom Redis. |
| `redis_auth_type` | Changed | `key` | All | `managed_identity` is rejected with `custom_redis`. |
| `redis_key` | Unchanged | Blank | Key or Key Vault | Password for Custom Redis, or the Key Vault secret name. |
| `redis_username` | New | Blank | Custom Redis | Optional ACL user, 1-128 characters with no whitespace or control characters. Blank authenticates as Redis `default`, which the colocated image disables. |
| `redis_tls_ca_source` | New | `system` | Custom Redis | `system`, `ca_bundle`, or `key_vault`. |
| `redis_tls_ca_bundle_id` | New | Blank | `ca_bundle` | Must resolve through the registry's `validate_selection()`. |
| `redis_tls_ca_secret_name` | New | Blank | `key_vault` | Key Vault secret-name rules. Requires Key Vault secret storage. |

Add the defaults to `functions_settings.py` beside the existing `redis_*` defaults, the field
definitions and validation to `admin_settings_fields.py`, and the v1 form handling to
`route_frontend_admin_settings.py` in both of its Redis save paths.

### Connection test

`_test_redis_connection()` in `route_backend_settings.py` accepts `username`, `tls_ca_source`,
`tls_ca_bundle_id`, and `tls_ca_secret_name` in addition to today's `endpoint`, `key`,
`auth_type`, `service_type`, and `port`. The stored-secret placeholder handling is unchanged.
The `SET ... EX 10` and `GET` round trip is unchanged.

Failures return stable, user-safe messages and never raw exception text:

| Condition | Message |
| --- | --- |
| Managed identity with Custom Redis | "Custom Redis supports password or Key Vault authentication only." |
| TLS verification failure | "The Redis certificate could not be verified. Confirm the host name matches the certificate and its CA is trusted." |
| `WRONGPASS` or `NOPERM` | "Redis rejected the credentials or the user's permissions." |
| Connection refused or timed out | "Redis did not respond at the configured host and port." |

### Monitoring, Explorer, and other consumers

- `describe_redis_connection()` adds `tls_ca_source` and `username_configured`, a boolean. It
  never returns secret values.
- The Redis INFO metrics are complete for open-source Redis, so the Azure Managed Redis note
  about missing INFO fields must not be shown for Custom Redis.
- The Redis Explorer needs no behavior change beyond the ACL allowlist.
- `_is_redis_ready()` in `functions_file_sync.py` keeps its semantics. Add a test that covers a
  Custom Redis configuration.
- The auth-type log lines in `app.py` and `app_settings_cache.py` name Custom Redis, and never
  the password.

## Admin UI specification

### Shared registry and v2

The v2 admin page is generated from the Redis sections in
`application/single_app/admin_settings_fields.py`.

| Field | Change |
| --- | --- |
| `redis_service_type` | Add the option "Custom Redis (self-managed)". Help explains that TLS is required and that the host name must match the certificate. |
| `redis_url` | Add a `label_variants` entry for Custom Redis: "Redis Host Name (must match the TLS certificate)". |
| `redis_port` | The placeholder for Custom Redis reads "Leave blank to use 6379". |
| `redis_auth_type` | Hide "Managed Identity" when `custom_redis` is selected. If the registry cannot hide a single option, add option-level `when` support to `application/v2_ui/src/lib/adminFields.ts` instead of declaring a second auth field. |
| `redis_key` | Add a Custom Redis label variant: "Redis Password", or "Key Vault Secret Name" with Key Vault. |
| `redis_username` | New `text` field shown only for Custom Redis. |
| `redis_tls_ca_source` | New `select`, shown only for Custom Redis. |
| `redis_tls_ca_bundle_id` | New `component`, `ca-bundle-select`, shown when the source is `ca_bundle`. Reuse the CA bundle picker from the model endpoint editor. |
| `redis_tls_ca_secret_name` | New `text` field shown when the source is `key_vault`, with the same Key Vault `requires` warning `redis_key` uses. |
| `connection-test` | Add the new values to `test_payload`. |

Code changes in v2:

- `application/v2_ui/src/lib/scaleRedis.ts`: label `custom_redis` as "Custom Redis
  (self-managed)".
- `application/v2_ui/src/components/admin/RedisMonitoringPanel.tsx`: show the Managed Redis
  INFO note only for Azure Managed Redis.
- The renderer: add the `ca-bundle-select` component, and option-level conditions if they are
  needed. `functional_tests/test_v2_admin_field_renderer_coverage.py` requires a renderer
  branch for every component.

### v1

- `application/single_app/templates/admin/_panes/redis-caching.html`: add the service option,
  the username field, the CA source select, the bundle picker, and the CA secret-name field,
  with help text that matches the registry.
- `application/single_app/static/js/admin/admin_settings.js`:
  - Show and hide the new fields in `updateRedisCanonicalAuthVisibility` and its neighbors.
  - Hide managed identity for Custom Redis.
  - Add the new values to the connection-test payload.
  - Label `custom_redis` in `formatRedisServiceType`.
- Update the Redis mirrors in `latest-features.html` if they render the connection fields.
- Render every value with safe text APIs. Never insert host names, user names, or bundle names
  as HTML.

## Deployer specification

### Contract shared by all deployers

| Input | Default | Notes |
| --- | --- | --- |
| Redis mode | Existing Azure Redis behavior | New value: colocated. |
| Host | Per-cloud recommendation | Container Apps, Container Instances, VM, or App Service tunnel (spike only). |
| Port | 6379 | Rejected on Container Apps when 80, 443, or 36985. |
| CPU and memory | 0.5 vCPU, 1 GiB | `REDIS_MAXMEMORY` is about 75% of memory. Validate per host. |
| Base image | Official `redis:8.x-trixie` digest | Overridable for ACR mirrors. |
| ACL user | `simplechat` | |
| TLS certificate | Existing Key Vault certificate or secret name | A self-signed Key Vault certificate is allowed only for non-production. |
| Subnet | New `/24` from the deployment VNet, or an existing subnet ID | Delegation depends on the host. |
| DNS name | `redis` in a deployer-created private DNS zone | Must match the certificate SAN. |
| VM image and size | None | VM host only. |

Every deployer must:

1. Require App Service VNet integration. In Bicep this is `enablePrivateNetworking`. Colocated
   Redis never gets a public endpoint.
2. Generate a random password of at least 32 characters into Key Vault. Never write it to
   outputs, logs, or parameter files.
3. Import the base image into ACR, then run `az acr build` for
   `application/external_apps/colocated_redis`.
4. Create **after** the image exists: a user-assigned identity with `AcrPull` and **Key Vault
   Secrets User**, the subnet and NSG, the host, and the private DNS zone and record.
5. Write the SimpleChat settings:

   | Setting | Value |
   | --- | --- |
   | `enable_redis_cache` | `true` |
   | `redis_url` | The DNS name |
   | `redis_service_type` | `custom_redis` |
   | `redis_port` | The configured port |
   | `redis_auth_type` | `key_vault` |
   | `redis_key` | The password secret name |
   | `redis_username` | The ACL user |
   | `redis_tls_ca_source` | `key_vault` for a deployer-generated certificate; otherwise `system` |
   | `redis_tls_ca_secret_name` | The public certificate secret, when the source is `key_vault` |

6. Derive cloud-specific values from `environment()` or deployment outputs, never from literal
   DNS suffixes.
7. Bump `deployers/version.txt` per `.github/instructions/update_deployer_version.instructions.md`.

### Ordering

The host must not be created before its image is in ACR. azd builds the SimpleChat image in the
`predeploy` hook (`deployers/azure.yaml`), after infrastructure is provisioned. Container
Instances and Container Apps both need a pullable image when the host is created.

- **Bicep/azd:** `main.bicep` provisions only the shared pieces: subnet, identity, role
  assignments, Key Vault secrets, and the DNS zone. A `postprovision` step builds the image,
  then deploys `modules/colocatedRedis.bicep` and its host submodules with
  `az deployment group create`.
- **Terraform:** a `terraform_data` or `null_resource` runs `az acr build`, and the host
  resources depend on it.
- **Azure CLI:** the script is already sequential, so it builds the image, then creates the
  host.

### Bicep and azd

- Extend `@allowed` for `redisCacheKind` in `deployers/bicep/main.bicep` with `colocated`, and
  add the colocated parameters to `main.bicep` and `main.parameters.json`.
- Add the subnet with host-specific delegation to `modules/virtualNetwork.bicep`. The default
  VNet is `10.0.0.0/21` with `10.0.0.0/24` and `10.0.2.0/24` in use, so `10.0.3.0/24` is the
  proposed default.
- Add `modules/colocatedRedis.bicep` with `containerApps`, `containerInstances`, and
  `virtualMachine` submodules.
- Map `colocated` to the settings above in `deployment_configuration.py` and `postconfig.py`.
  Skip the Azure Redis role assignments in `setPermissions.bicep` and
  `setNativeWebAppPermissions.bicep`.
- Add the colocated environment values to `deployers/azure.yaml` for postconfig.

### Terraform

Terraform provisions no Redis today (`deployers/terraform/ReadMe.md`). Add colocated Redis
only:

- Variables for the contract inputs.
- `random_password`.
- Key Vault secrets.
- Container Apps, Container Instances, or VM resources selected by host.
- The subnet, NSG, private DNS zone, and record.
- The SimpleChat settings, written through the existing app-settings path in `main.tf`.

### Azure CLI

Add parameters to `deployers/azurecli/deploy-simplechat.ps1`, one function per host, subnet
delegation checks, and the settings write. Replace the "no Redis" note in
`deployers/azurecli/README.md` with the colocated option.

## Security and compliance

- **Encryption in transit:** TLS 1.2 or 1.3 on every hop, with no plaintext listener. Hostname
  and certificate verification are always on for Custom Redis.
- **Authentication:** a named ACL user, the `default` user disabled, and a password of at least
  32 random characters held in Key Vault. Two passwords can be valid during rotation.
- **Least privilege:** a deny-by-default command allowlist, administrative commands disabled,
  and no Redis modules.
- **Network isolation:** private addresses only, NSGs limited to the App Service integration
  subnet, and no public IP on any host.
- **Supply chain:** the base image pinned by digest, built and stored in the customer ACR,
  scanned before promotion, and pulled with managed identity. No registry passwords and no ACR
  admin user.
- **Secrets handling:** secrets live in Key Vault, reach the container as files on tmpfs, never
  appear in logs or command lines, and the connection test returns sanitized errors.
- **Admin connection test:** remains admin-only. Custom Redis lets an admin point SimpleChat at
  any host and port reachable from its VNet, as the Azure options already do. Issue #1344
  tracks a destination registry that could later constrain this.

### FIPS

The official image links the distribution's OpenSSL and makes no FIPS 140 claim. An OpenSSL
FIPS provider counts as validated only when it is built from validated source and configured
according to its security policy
([OpenSSL README-FIPS](https://github.com/openssl/openssl/blob/openssl-3.5/README-FIPS.md)).
Customers that require validated cryptography set `REDIS_BASE_IMAGE` to an approved
FIPS-enabled Redis 8 image and verify it themselves. SimpleChat documents that path but does
not certify it.

## Operations

- **Password rotation:**
  1. Write the new secret version.
  2. Restart the Redis host with `REDIS_PASSWORD_PREVIOUS` set to the old value, so both
     passwords are valid.
  3. Restart SimpleChat, which reads the new password when it builds its clients.
  4. Restart the Redis host without the previous password.

  Container Instances needs a redeployment for each Redis host restart.
- **Certificate rotation:** replace the Key Vault certificate or secret, then restart the Redis
  host. SimpleChat needs no change while the CA is unchanged.
- **Patching:** re-pin the base digest on upstream security releases, rebuild in ACR, and roll
  the host. VM hosts also need OS patching.
- **Restarts:** every Redis restart clears sessions and caches. Users may need to sign in again,
  and caches warm up again. Schedule updates in a maintenance window.
- **Monitoring:**
  - The SimpleChat Redis Metrics card reads INFO.
  - Host metrics come from Azure Monitor.
  - Redis logs go to stdout, which Container Apps and Container Instances send to Log Analytics.
    On the VM, logs go to journald and Azure Monitor Agent.

## Testing and validation

| Area | Tests |
| --- | --- |
| Client factory | Extend `functional_tests/test_redis_client_factory.py`: Custom Redis kwargs, `ssl_check_hostname=True`, `ssl_cert_reqs='required'`, CA data per source, ACL username, default port 6379, and rejection of managed identity. |
| Service type | Extend `functional_tests/test_redis_service_type_detection.py`: `custom_redis` is never auto-detected, explicit selection works, and the port override still wins. |
| Settings | Registry integrity, field contract, and validation tests for the new keys, plus `functional_tests/test_v2_admin_field_visibility.mjs` for the new dependencies. |
| Connection test | Payload handling, the four safe error messages, and no raw exception text. |
| Monitoring | Extend `functional_tests/test_cosmos_wave5a3_redis_monitoring.py` for the Custom Redis description, with no secret fields. |
| CA registry | A bundle referenced by Redis cannot be deleted. Resolution failure falls back safely. |
| UI | v1: `ui_tests/test_admin_redis_monitoring_settings_ui.py` plus a Custom Redis visibility test. v2: an admin page test for the new fields and payload. |
| Deployers | Extend `functional_tests/test_postconfig_redis_cache_configuration.py` for the colocated mapping. Also run `az bicep build`, `terraform validate`, and a PowerShell parse check of the CLI scripts. |
| Container contract | Static tests for the Dockerfile and wrapper: pinned digest, no plaintext port, ACL default user off, and no secret echo. Then `az acr build`, and a live run that rejects plaintext, anonymous, and `default`-user clients and passes the Redis functional suite under the ACL. |
| Per cloud | A deployment smoke test per host in Commercial and Government. Secret and Top Secret runs are performed by the customer. |

Follow `.github/instructions/location_of_functional_tests.instructions.md` and
`.github/instructions/include_config_version_in_functional_test_files.instructions.md` for new
test files, and run the full suites listed in
[COLOCATED_REDIS_PLAN.md](./COLOCATED_REDIS_PLAN.md) before each phase closes.

## Documentation obligations

- `docs/admin/scale.md`: the Redis Cache section and its settings table gain Custom Redis and
  the new keys.
- `docs/_data/features.yml`: update the Redis capability summary.
- `docs/explanation/features/AZURE_MANAGED_REDIS_SUPPORT.md`: link to Custom Redis.
- `application/external_apps/colocated_redis/ReadMe.md`: the build and environment contract.
- Deployer READMEs for Bicep, Terraform, and Azure CLI.
- Release notes in `docs/explanation/release_notes.md` and a `docs/latest-release/` entry, per
  `.github/instructions/update_release_notes.instructions.md`.
- Regenerate `docs/_data/app_surface.yml` with `scripts/build_docs_inventory.py` if navigation
  changes, and run `functional_tests/test_docs_app_surface_coverage.py`.

## Phase 0 validation items

These are unverified or disputed in public documentation and must be settled before the
dependent phase starts.

1. Container Apps TCP ingress passes TLS through end to end, so Redis's own certificate reaches
   the client. Only a GitHub staff comment and the absence of TCP TLS features support this.
2. A deployer-created private DNS name pointing at a Container Apps environment's static IP
   reaches a TCP app, given that custom domains are rejected for TCP apps.
3. Idle-connection behavior on Container Apps TCP ingress, and whether `tcp-keepalive 60` with
   redis-py `health_check_interval=30` is enough.
4. File ownership and mode of Container Apps and Container Instances secret mounts, and whether
   Container Apps keeps `CAP_SETUID` and `CAP_SETGID` so the upstream privilege drop works.
5. How to keep the Container Instances DNS record current. Microsoft documents no way to
   reserve a group's private IP, so compare automating the record update, an internal load
   balancer, and NGroups (preview).
6. Container Instances image pull from a private-endpoint ACR, and outbound behavior where
   Virtual Network NAT is unavailable, such as IL6.
7. Container Apps status in Azure Government for the customer's impact level, and service
   availability in Secret and Top Secret through the account team.
8. Azure Linux, Ubuntu, or RHEL image availability for the VM host in each cloud.
9. ACR Tasks (`az acr build`) availability in Secret and Top Secret. If it is unavailable,
   document a path that builds in an approved environment and imports the image by digest.
10. The App Service tunnel spike and its exit criteria.

## Out of scope and follow-ups

- Turning on `ssl_check_hostname` for Azure Cache for Redis and Azure Managed Redis, which today
  inherit redis-py 5.3.1's `False` default. Recommend a separate issue, because it changes
  behavior for existing deployments.
- Upgrading redis-py beyond 5.3.1.
- Redis replication, Sentinel, or cluster topologies.
- Mutual TLS client authentication.
- Generalizing the CA bundle registry's model-specific route names.

## References

- Container Apps: [ingress overview](https://learn.microsoft.com/azure/container-apps/ingress-overview),
  [configure ingress](https://learn.microsoft.com/azure/container-apps/ingress-how-to),
  [networking](https://learn.microsoft.com/azure/container-apps/networking),
  [revisions](https://learn.microsoft.com/azure/container-apps/revisions),
  [health probes](https://learn.microsoft.com/azure/container-apps/health-probes),
  [manage secrets](https://learn.microsoft.com/azure/container-apps/manage-secrets).
- Container Instances: [virtual network concepts](https://learn.microsoft.com/azure/container-instances/container-instances-virtual-network-concepts),
  [secret volumes](https://learn.microsoft.com/azure/container-instances/container-instances-volume-secret),
  [ACR with managed identity](https://learn.microsoft.com/azure/container-instances/using-azure-container-registry-mi),
  [troubleshooting, including port mapping](https://learn.microsoft.com/azure/container-instances/container-instances-troubleshooting).
- App Service: [custom containers](https://learn.microsoft.com/azure/app-service/configure-custom-container),
  [sidecars](https://learn.microsoft.com/azure/app-service/overview-sidecar),
  [TLS and end-to-end encryption](https://learn.microsoft.com/azure/app-service/overview-tls).
- Azure Government: [product roadmap](https://learn.microsoft.com/azure/azure-government/documentation-government-product-roadmap),
  [FedRAMP and DoD audit scope](https://learn.microsoft.com/azure/azure-government/compliance/azure-services-in-fedramp-auditscope).
- Redis: [licenses](https://redis.io/legal/licenses/),
  [TLS](https://redis.io/docs/latest/operate/oss_and_stack/management/security/encryption/),
  [ACL](https://redis.io/docs/latest/operate/oss_and_stack/management/security/acl/),
  [official image documentation](https://github.com/docker-library/docs/blob/master/redis/README.md).
- redis-py: [connections](https://redis.readthedocs.io/en/stable/connections.html).
