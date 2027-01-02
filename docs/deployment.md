# Deployment and optional settings

For a new installation, use [docker-compose.yml](../docker-compose.yml). It runs
PrintStash as one container — web UI and full API, with SQLite and local
storage. The short file uses the image's built-in defaults and rotates the
container's logs (three files of 10 MB); you only add settings you need. For every setting, PostgreSQL or S3, see
[Advanced deployment](#advanced-deployment-every-setting-postgresql-and-s3).

Configure [printer cameras](cameras.md) for LAN snapshots and live views. The
container includes a go2rtc camera gateway for network video protocols and
hardware transcoding.

## Install

Install Docker with the Compose plugin, then follow the
[Quick Start](../README.md#quick-start) to download the Compose file and pin
the published image. If you already have PrintStash, follow the
[upgrade guide](../UPGRADE.md) using your existing Compose project and data.

Open `http://localhost:3000` or `http://<server-ip>:3000`. Use a trusted network and create your administrator account in the browser.
The first person to complete registration owns the installation.
There is no default account. Follow [First use from the browser](first-run.md)
to complete setup. Database migrations run automatically at startup.

From a repository checkout, `docker compose up -d` in the repository root uses
the same file. The commands below work in either place.

The container runs nginx, the API and the camera gateway side by side. `PUID`/`PGID`, automatic
migrations and the Settings restart button work through the API entrypoint. The
gateway runs as its own reserved user (`10002`), which cannot read `/data`, so
`PUID` and `PGID` cannot be `10002`, and the container must start as root.
If any process exits, the container exits and Compose restarts it.

When the entrypoint switches from root to the configured user, it sets Linux
`no_new_privs` before running migrations and starting the application. This also
applies to workers. If you start an API or worker container directly as a
non-root user, set Docker's `--security-opt=no-new-privileges` for the same
protection.

## Download through a mirror

The image is published only on `ghcr.io`, which is slow or unreachable from some
networks. Docker's `registry-mirrors` setting does not help: it applies only to
Docker Hub. If you have a mirror of GHCR that you trust, put its address in front
of the image name in `.env`:

```dotenv
PRINTSTASH_IMAGE=<mirror-host>/xiao-villamor/printstash
```

A mirror can serve a different image than the one published. To make Docker
refuse it, add the digest to the version. Copy it from the
[package page](https://github.com/xiao-villamor/PrintStash/pkgs/container/printstash)
on GitHub, not from the mirror:

```dotenv
PRINTSTASH_VERSION=<version>@sha256:<digest>
```

Then run `docker compose pull && docker compose up -d`. PrintStash does not run or
recommend any mirror.

Without a mirror, download the image on a computer that reaches GHCR and copy it
over. Both computers need the same processor type, or name the server's type with
`--platform linux/amd64` or `--platform linux/arm64`:

```bash
docker pull ghcr.io/xiao-villamor/printstash:<version>
docker save -o printstash.tar ghcr.io/xiao-villamor/printstash:<version>
# on the server
docker load -i printstash.tar
```

## Images from a fork or a local build

To use an image published from your fork, set these optional values in `.env`:

```dotenv
PRINTSTASH_IMAGE=ghcr.io/your-github-account/printstash
PRINTSTASH_VERSION=latest
PRINTSTASH_HTTP_PORT=3000
```

Build from a checkout with Docker Buildx (the API and frontend both come from
that checkout; no published PrintStash base image is required):

```bash
docker buildx bake
PRINTSTASH_IMAGE=printstash PRINTSTASH_VERSION=local docker compose up -d
```

[docker-bake.hcl](../docker-bake.hcl) declares every image. `docker buildx bake
--list=targets` shows them and `--list=variables` shows what you can set. To
build all four for your own registry and push them:

```bash
REGISTRY=registry.example.com/printstash TAG=1.2.3 docker buildx bake publish --push
```

The **GHCR Release Images** workflow publishes native AMD64 and ARM64 images
on release tags after the same commit passes `CI` and a manual or nightly
`Deep CI` run. Run **Manual Docker Images** on `main` to publish `latest` after
its `CI` run passes. Both use the repository owner's GHCR namespace
and the built-in `GITHUB_TOKEN`; a separate registry password is unnecessary.
Run **GHCR Nightly Images** manually on `main` after its `CI` run passes:

```bash
gh workflow run nightly.yml --ref main
```

It publishes `nightly` plus a `nightly-<commit>` tag for each image without
changing `latest`.
For the single-container deployment, set `PRINTSTASH_VERSION=nightly` in `.env`.
Pin `nightly-<commit>` to test a specific build after later nightly runs.
A pull request that changes the frontend also builds the web image. The API
images are built only for a release, a manual publication or Deep CI.
The publication workflow builds every image once per native architecture,
smokes each digest, then promotes only the tested digests to shared tags.

The **Image layers** workflow compiles DuckDB, OpenDAL, SQLite and the Rust
kernels on `main` when one of them changes, and saves them to the
`printstash-cache` package. The publication workflows download them. Make that
package public too if other machines should read it without signing in. For a
local build of a fork, set `CACHE` to the fork's own package.

On a fork, enable Actions before running the manual workflow. After the first
publish, open the `printstash` package's settings and change visibility to
**Public** if anonymous downloads are wanted. GHCR initially creates packages
as private even for public repositories; see
[GitHub's container registry documentation](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).

### Unraid, CasaOS and other container dashboards

For Unraid, use the [single-container template](../templates/printstash.xml)
and its [installation and migration guide](../unraid/README.md). Manifests for
Runtipi, Umbrel, CasaOS/ZimaOS and Cosmos Cloud are kept in
[`catalogues/`](../catalogues/README.md) and published to those stores with each
release. On other container dashboards, add the published image as a custom
container with these settings:

| Setting | Value |
| --- | --- |
| Image | `ghcr.io/xiao-villamor/printstash:latest` (or your fork's namespace) |
| Icon URL | `https://raw.githubusercontent.com/xiao-villamor/PrintStash/main/frontend/public/logo.png` |
| Network | Bridge |
| Web port | Host port of your choice → container TCP port `3000` |
| Persistent folder | A dedicated host folder → `/data` (read/write) |
| Environment | `VAULT_RESTART_ENABLED=true`, and either `VAULT_SETUP_MODE=trusted_network` (register in the browser from the LAN) or `VAULT_SETUP_MODE=environment` with `VAULT_SETUP_ADMIN_USERNAME` and `VAULT_SETUP_ADMIN_PASSWORD` (create the administrator at first start) |
| Restart policy | `unless-stopped` |
| Stop timeout | `60` seconds |

The `/data` mount retains the SQLite database, uploaded files, thumbnails,
staging and backups across container updates. The image also includes the full
backend's optional storage adapters; SQLite remains the default database.
For host-folder ownership, set `PUID` and `PGID` to positive numeric IDs that
should own the data (both default to `10001`). Leave the image's entrypoint and
command at their defaults so ownership setup and migrations run before startup.

Open `http://<server-ip>:<host-port>` on a trusted network and complete the initial
administrator registration. The frontend proxies the API internally, so only
port `3000` needs publishing. The Unraid template supplies these settings
through one container. Other dashboards can use the custom-container settings
above.
The same PNG is available from your running frontend at `/logo.png`.

## Add an optional setting

MyMiniFactory account connection requires OAuth application credentials on the
API container: `VAULT_MMF_CLIENT_ID` and `VAULT_MMF_CLIENT_SECRET`. Register
`https://<your-public-origin>/api/v1/provider-connections/myminifactory/callback`
as the OAuth callback URL with MyMiniFactory, using the exact scheme and host
through which users open PrintStash. Restart the API after setting both values.
Without them, the connection endpoint returns `provider_not_configured` and
cannot start authorization. Cults uses the credentials entered by each user
and does not use these MyMiniFactory settings.

Add settings under `services.printstash.environment` in your downloaded file.
Keep `VAULT_RESTART_ENABLED: "true"`, which lets Settings restart the supervised
API. For example, to retain remembered logins for seven days:

```yaml
services:
  printstash:
    environment:
      VAULT_RESTART_ENABLED: "true"
      VAULT_REMEMBER_ME_DAYS: "7"
```

This is a fragment to merge into the existing `printstash` service, **not a
replacement for the whole file**. Keep its image and volumes. Quote environment
values, especially booleans and numbers. After editing, apply the change:

```bash
docker compose up -d
```

Alternatively, save a fragment as `docker-compose.override.yml` beside
`docker-compose.yml`; Compose loads it automatically with `docker compose up -d`.

A `.env` file supplies values for `${VARIABLE}` expressions in Compose. It does
**not** automatically pass every variable to the API. The default `docker-compose.yml` only
interpolates `PRINTSTASH_IMAGE`, `PRINTSTASH_VERSION` and `PRINTSTASH_HTTP_PORT`.
For another setting, add it to `printstash.environment`, either directly as above
or by reference:

```yaml
services:
  printstash:
    environment:
      VAULT_SETUP_ALLOWED_HOSTS: ${VAULT_SETUP_ALLOWED_HOSTS:-}
```

For a custom hostname, put `VAULT_SETUP_ALLOWED_HOSTS=printstash.example.net` in `.env`. Keep files containing
credentials private and outside version control. Do not copy the entire example
environment just to get started.

## Port and image version

These are the only optional variables already wired into the default `docker-compose.yml`:

| Variable | Default | Purpose |
| --- | --- | --- |
| `PRINTSTASH_HTTP_PORT` | `3000` | Web port on the Docker host. |
| `PRINTSTASH_VERSION` | `latest` | Image tag. |
| `PRINTSTASH_IMAGE` | `ghcr.io/xiao-villamor/printstash` | Image name, for a fork, a local build or [a mirror](#download-through-a-mirror). |

For example, put this in `.env` beside the downloaded Compose file:

```dotenv
PRINTSTASH_HTTP_PORT=8080
```

Run `docker compose up -d` and open `http://<server-ip>:8080`.
To pin a release, add `PRINTSTASH_VERSION=<published-image-tag>` using a tag from
[Releases](https://github.com/xiao-villamor/PrintStash/releases); update it
deliberately when upgrading.

## Data and host folders

PrintStash keeps everything under one directory in the container, `/data`, and
the default `docker-compose.yml` mounts one named volume, `printstash`, there:

| Container path | Contents |
| --- | --- |
| `/data/db` | SQLite database and generated credentials key |
| `/data/files` | Uploaded files: the library |
| `/data/thumbs` | Thumbnails |
| `/data/staging` | Uploads and imports in progress |
| `/data/backups` | Local backup archives |
| `/data/repositories` | Encrypted incremental backup repositories |
| `/data/artifact-cache` | Optional local cache for remote storage |
| `/data/ai-models` | Downloaded AI search models |
| `/data/failure-model` | [Failure detection model](failure-alerts.md), if you install it |

At startup, PrintStash repairs ownership of `/data` itself and the app-owned
paths in the table (or their configured overrides), and removes access for
other users from those directories. The `PGID` group keeps its access. Other directories beneath
`/data`, such as a mounted Library source at `/data/library`, are left untouched
and can be read-only. Keep source mounts separate from the app-owned paths above;
those paths must remain writable by PrintStash.

**Keep `/data` one mount**, so imports are hard-linked rather than copied. See
[Hard-linked imports](#hard-linked-imports) for which layouts keep that.

Docker prefixes the volume name with the Compose project name, normally the
directory name. Keep that directory/project name when updating so the app finds
its data. `docker compose down` preserves volumes; **`docker compose down -v`
deletes them**.

For a host folder, replace the volume with one bind mount and add the host
owner's numeric IDs to the existing `environment` mapping:

```yaml
services:
  printstash:
    environment:
      VAULT_RESTART_ENABLED: "true"
      PUID: "1000"
      PGID: "1000"
    volumes:
      - ./data:/data
```

Use `id -u` and `id -g` on the host to find the intended owner. Both IDs must be
positive; omitted IDs default to `10001:10001`. The entrypoint repairs ownership
before running migrations as the unprivileged user. Replacing the named volume
with an empty host folder does not move existing data: back up and migrate it
first.

### Moving one directory to another disk

Every path above is a child of `VAULT_DATA_ROOT`, and each can be moved on its
own, for example library files onto a large HDD while the database stays on an
SSD. Mount the other disk inside the container and point the matching variable
at it; `docker-compose.advanced.yml` shows each one, commented out.

| Variable | Default |
| --- | --- |
| `VAULT_DATA_ROOT` | `/data`. The parent of every path below; leave it alone in the container. |
| `VAULT_DATA_DIR` | `/data/files` |
| `VAULT_THUMB_DIR` | `/data/thumbs` |
| `VAULT_STAGING_DIR` | `/data/staging` |
| `VAULT_BACKUP_DIR` | `/data/backups` |
| `VAULT_RUSTIC_ROOT` | `/data/repositories` |
| `VAULT_ARTIFACT_CACHE_ROOT` | `/data/artifact-cache` |
| `VAULT_EMBEDDING_CACHE_DIR` | `/data/ai-models` |
| `VAULT_FAILURE_MODEL_DIR` | `/data/failure-model` |
| `VAULT_DB_URL` | `sqlite:////data/db/printstash.sqlite`, or a PostgreSQL URL |
| `VAULT_SECRETS_KEY_FILE` | `/data/db/.printstash-secrets-key` |

An empty value means the default. **Move `VAULT_DATA_DIR` and
`VAULT_STAGING_DIR` together**, onto the same mount; see below for why.

### Incremental backup storage

The full image includes Rustic 0.12.1. Lite installations retain standalone
archives. For [incremental backups](disaster-recovery.md#incremental-backups),
mount a dedicated disk outside the managed folders, for example at
`/mnt/backups`, and set `VAULT_RUSTIC_ROOT=/mnt/backups`. Provision that
mount with permissions for the service user before starting PrintStash.
An override outside the data root is managed by the operator. Make sure a
missing host mount prevents startup. A second folder on the same disk cannot
protect you from disk failure.

In a split deployment, use the same full image, key, storage paths, repository
mounts and backup directory on the API and worker. Keep the backup directory
persistent because it holds prepared exports and recovery receipts. Confirm
you can prepare and download a snapshot before enabling a schedule.

### Hard-linked imports

Every upload, URL import, library-transfer archive and printer capture is first
written to the staging directory. When the filesystem supports it, publication
into the local library uses a **hard link**: the staged file *becomes* the
library file. The link avoids a second copy, regardless of file size.
Saving a local original still waits for the file and its destination directory
to sync. Slow storage can delay the import even when hard links work.

A hard link works only **within one mount**. Linux refuses one between two
mounts even when both sit on the same disk. PrintStash then copies the file
instead. Nothing breaks, but every import gets slower as files grow and briefly
needs twice its size in free space. Ordinary file-upload staging also falls
back to an exclusive copy if its own filesystem refuses hard links (for example,
Unraid SHFS with hard-link support disabled). Existing files are never overwritten.
The fallback returns only after copying and syncing the bytes; interrupted copies
can leave an unreferenced partial staging file. See the
[Unraid upload and logging guide](../unraid/README.md#uploads-on-mntuser).

| Layout | Imports |
| --- | --- |
| One named volume or one host folder at `/data` (both Compose files) | Hard link |
| `VAULT_DATA_DIR` and `VAULT_STAGING_DIR` moved together to one other mount, e.g. both under `/mnt/hdd` | Hard link |
| **A second volume or host folder mapped onto a subfolder of `/data`**, e.g. `- hdd:/data/files` next to `- printstash:/data` | **Copy.** The subfolder is its own mount, even though no variable changed |
| `VAULT_DATA_DIR` on another mount while `VAULT_STAGING_DIR` stays on `/data`, or the reverse | **Copy** |
| One volume per subfolder (the layout of earlier releases) | **Copy** |
| A filesystem without hard links, such as some SMB/CIFS or FUSE mounts | **Copy** |
| S3, WebDAV or SFTP primary storage | Upload. There is no local file to link; this is not a misconfiguration |

Two more cases always copy by design: write-back into a mounted Library source
(that folder is its own mount), and thumbnails (they are generated, not
staged).

**How you are told.** PrintStash checks this at every start. When imports will
copy:

- Settings shows **"Imports are copied, not hard-linked"**, both on the overview
  and on the Storage section.
- For separate mounts, the log says `imports copy every staged file: staging (…) cannot hard-link into the library (…)`.
- For a filesystem without hard links, one startup warning names the affected
  root and explains that publication uses extra temporary space for copying.
  Staging is checked even when the Vault provider is remote.
- `GET /api/v1/health/details` reports
  `components.storage.diagnostics.staged_hardlink: false` for local imports.
  `components.storage.diagnostics.staging` records staging's `hardlink`,
  `exclusive_create`, `directory_fsync` and `fs_kind` capabilities for every
  provider; its warnings also appear in the storage capability response.

**Avoiding the extra copies** requires staging and the library to share a mount
that supports hard links, then restarting. A single SHFS/FUSE mount can still
require copying; uploads continue to work without relocating it:


- Remove a volume mapped onto a subfolder of `/data`, after copying its contents
  into the main volume the way [UPGRADE.md](../UPGRADE.md#0140-one-data-volume)
  moves the old volumes.
- Or, when files must live on another disk, point **both** `VAULT_DATA_DIR` and
  `VAULT_STAGING_DIR` at that disk's mount.

Also good to know:

- **Unraid:** keep the appdata share on one pool, as the template does by
  default. A share spread across array disks can put staging and files on
  different disks, and a link between disks falls back to a copy.
- **Nothing is left behind.** The staged name is removed once the link exists,
  so backups, `du` and file browsers see each file once.
- **Permissions:** a linked file is narrowed to `0600`, the same as a file
  PrintStash creates itself.
- **Free-space checks** still reserve room for a copy, so a nearly full disk is
  refused cleanly even when the link would have needed no space.

To index an existing library folder, add a mount such as
`/path/to/library:/library:ro` to the service's existing volume list, then add
`/library` as a Library source in the app. A new source is read-only and writes
nothing into the folder, so `:ro` is enough. Remove `:ro` only for a source whose
write-back you switch on, so new revisions are created inside that folder.

## Upload limits

The default per-file limit is 512 MiB. If you change it, set both the API limit
and nginx's whole-request limit. Allow at least 16 MiB of multipart headroom.
For 1 GiB uploads:

```yaml
services:
  printstash:
    environment:
      NGINX_CLIENT_MAX_BODY_SIZE: "1040m"
      VAULT_MAX_UPLOAD_MB: "1024"
```

In `docker-compose.advanced.yml`, `NGINX_CLIENT_MAX_BODY_SIZE` belongs to the
`frontend` service instead. An external reverse proxy must also allow the larger
request body. In the default `docker-compose.yml`,
`VAULT_MAX_REQUEST_MB` alone has no effect; that interpolation belongs to
`docker-compose.advanced.yml`.

## API settings reference

Add only the settings you need under `services.printstash.environment` (or
`services.api.environment` in `docker-compose.advanced.yml`).
These defaults apply when the setting is omitted.

### Login and sessions

| Variable | Default | Purpose |
| --- | --- | --- |
| `VAULT_SETUP_MODE` | `disabled` in the API; `trusted_network` in Compose | How an unconfigured installation gets its first administrator. `trusted_network`: browser registration from the local network. `environment`: created at startup from `VAULT_SETUP_ADMIN_*`; the browser cannot register. `disabled`: no first-run path; use it for an internet-facing installation once set up. Contradicting combinations (credentials without `environment`, or `environment` without valid credentials) keep setup closed and the setup page names the variables to fix. |
| `VAULT_SETUP_ALLOWED_HOSTS` | Empty | Extra comma-separated hostnames allowed for initial registration. Localhost, private addresses, `.local`, `.localhost`, and `.home.arpa` are already allowed. Tailscale names (`*.ts.net`) and `100.x` addresses must be listed here. |
| `VAULT_PRINTER_DISCOVERY_NETWORK` | `auto` | How [printer discovery](printer-discovery.md) sees the network. `auto` looks at the interfaces. `local` and `bridge` correct a wrong guess. `off` stops looking for printers. |
| `VAULT_NATIVE_PRINTER_QUEUES` | Unset | Allow sending to individual [LAN printers](provider-support.md#native-lan-queues) from the server. Only UltiMaker needs it; the others can be allowed in the printer's settings. Treat the JSON object as a secret when using UltiMaker pairing. |
| `VAULT_ANALYTICS_URL` | `duckdb:///analytics/prints.duckdb` in the image and basic Compose, empty in advanced Compose and from-source installs | Enable the local projection with a DuckDB file inside `VAULT_DATA_ROOT`. Use one process with `VAULT_PROCESS_ROLE=all` and `VAULT_API_RUNS_JOBS=true`. From-source installs also need `uv sync --extra analytics`. Leave the URL empty for shared deployments. Inspect projection status in `/api/v1/health/details`. DuckDB publishes its x86-64 builds for x86-64-v3 CPUs (Haswell or newer); the amd64 image also carries a build for older CPUs and selects it at startup. A from-source install on an older CPU pauses analytics with the reason `unsupported_cpu`. Statistics uses the current DuckDB projection and reads the transactional vault while the projection is disabled, pending, or unavailable. |
| `VAULT_ANALYTICS_TELEMETRY_ENABLED` | `true` in basic Compose, `false` elsewhere | Record printer telemetry into the DuckDB projection. An administrator can override it in first-run setup (**Save printer readings**) or under **Settings → Maintenance → Printer readings**. |
| `VAULT_ANALYTICS_TELEMETRY_INTERVAL` | `30s` | How often each printer with live status is sampled: `5s`, `15s`, `30s` or `60s`. Each sample is one background Job and one row per printer, so a longer interval stores less and does less idle work. Charts never offer a step shorter than the interval. Overridden by the Settings choice. |
| `VAULT_ANALYTICS_TELEMETRY_RETENTION` | `90d` | Default retention for printer telemetry. Use `forever` or a duration between `1d` and `3650d`. An administrator can override or restore the default under **Settings → Maintenance → How long to keep printer readings**. Shortening deletes expired readings in the background. |
| `VAULT_SETUP_ADMIN_USERNAME` | Empty | With `VAULT_SETUP_MODE=environment`, creates the first administrator at startup when the installation has no owner. The administrator then signs in and chooses storage. Used once: it never changes an existing account. See [first use](first-run.md#an-administrator-from-the-deployment). |
| `VAULT_SETUP_ADMIN_PASSWORD` | Empty | Password for that administrator, at least 8 characters. Required in `environment` mode. Changing it later does not change the account's password. |
| `VAULT_SETUP_ADMIN_EMAIL` | Empty | Optional email for that administrator. |
| `VAULT_JWT_SECRET` | Generated and stored in the database | Manage your own signing secret; generate with `openssl rand -hex 32`. |
| `VAULT_SECRETS_KEY` | Generated key file in `/data/db` | External key for stored credentials. Preserve it with backups; changing it requires a planned key migration. |
| `VAULT_SESSION_COOKIE_SECURE` | `false` | Set `true` when accessed through HTTPS. |
| `VAULT_ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Ordinary login lifetime in minutes. |
| `VAULT_REMEMBER_ME_DAYS` | `2` | Remembered login lifetime in days. |

### OpenID Connect / SSO

Local login works without an identity provider. To enable OIDC, configure these
on the API for your provider:

| Variable | Default | Purpose |
| --- | --- | --- |
| `VAULT_OIDC_ENABLED` | `false` | Enable OIDC login. |
| `VAULT_OIDC_ISSUER_URL` | Empty | Provider issuer URL. |
| `VAULT_OIDC_CLIENT_ID` | Empty | Registered client ID. |
| `VAULT_OIDC_CLIENT_SECRET` | Empty | Registered client secret. |
| `VAULT_OIDC_REDIRECT_URI` | Empty | Explicit callback URL; otherwise derived from the request. |
| `VAULT_OIDC_SCOPES` | `openid profile email groups` | Requested scopes. |
| `VAULT_OIDC_USERNAME_CLAIM` | `preferred_username` | Username claim. |
| `VAULT_OIDC_GROUPS_CLAIM` | `groups` | Group membership claim. |
| `VAULT_OIDC_ADMIN_GROUPS` | `printstash-admins` | Groups granted administrator access. |
| `VAULT_OIDC_DISPLAY_NAME` | `Single sign-on` | Login button text. |
| `VAULT_OIDC_ALLOW_INSECURE_HTTP` | `false` | Allow HTTP provider endpoints for local testing only. |

### Remote MCP

An administrator turns remote MCP on or off under **Settings → API &
assistants → Let assistants connect**, without a restart. To start with it on,
set `VAULT_MCP_PUBLIC_URL` to the exact HTTPS URL of your vault ending in
`/mcp`, for example `https://vault.example.com/mcp`. The variable applies until
someone saves a choice in Settings. PrintStash serves both the MCP resource and its OAuth authorization
server. People can approve access with their PrintStash password or the vault's
optional single sign-on.

The proxy must preserve the configured public host and pass through bearer
authorization. The bundled frontend proxy routes `/mcp`, the consent path under
it, the OAuth endpoints and both metadata documents. For an external proxy,
forward `/mcp`, `/mcp/consent/`, `/authorize`, `/token`, `/register`,
`/revoke`, `/.well-known/oauth-authorization-server` and
`/.well-known/oauth-protected-resource/mcp` to the API.

PrintStash supports authorization code with S256 PKCE, client ID metadata
documents and dynamic client registration. An approved scope grants access only
within the user's role and collection permissions. See
[how to connect a client](mcp.md#connect-from-printstash).

### Optional slicing

The default installation includes no engine. Follow the
[OrcaSlicer adapter guide](../integrations/orca-engine/README.md) to install
your own engine, approve compatible profiles and test the connection.
The Docker examples use a restricted local Unix socket. Neither the engine
nor the host's Docker socket needs to be mounted inside PrintStash.

| Variable | Default | Purpose |
| --- | --- | --- |
| `VAULT_SLICING_RUNNER` | Empty | Absolute path to the executable adapter or Unix socket client in the API and worker environment. |
| `VAULT_SLICING_CONFIG` | Empty | Absolute path to that adapter's protected configuration or the client's socket configuration. |
| `VAULT_SLICING_PROVIDERS` | Empty | Absolute path to a [provider registry](slicers.md#configure-slicing-engines) for up to four installations. Takes precedence over the runner pair. |
| `VAULT_SLICING_BROWSER_RUNTIME` | Empty | Absolute path to the [local WebAssembly bundle](slicers.md#slice-in-the-browser). Use the same read-only directory in the API and workers. |

Set both variables on the API and any worker handling slices. Clear both and
restart those processes to disable new slicing. Keep a separate backup of
the engine and approved presets. The installation's data backup excludes
external executables and configuration. Temporary previews use the staging
space and expire after `VAULT_STAGING_IMPORT_LEASE_HOURS` (24 by default).

### Imports, capacity, and diagnostics

| Variable | Default | Purpose |
| --- | --- | --- |
| `VAULT_MAX_UPLOAD_MB` | `512` | Per-file upload cap; also adjust `NGINX_CLIENT_MAX_BODY_SIZE` as above. |
| `VAULT_MAX_ARCHIVE_ENTRIES` | `500` | Files an archive import may hold, counting every opened inner archive. |
| `VAULT_MAX_ARCHIVE_ENTRY_MB` | `512` | Largest single file inside an archive. |
| `VAULT_MAX_ARCHIVE_UNCOMPRESSED_MB` | `2048` | Uncompressed size of an archive import, counting every opened inner archive. |
| `VAULT_MAX_ARCHIVE_DEPTH` | `32` | Folder depth of a path inside an archive, through its inner archives. |
| `VAULT_MAX_ARCHIVE_PATH_BYTES` | `1024` | Length of a path inside an archive, through its inner archives. |
| `VAULT_MAX_ARCHIVE_LAYERS` | `3` | Archive layers an archive import opens. The uploaded archive is layer 1 and an archive inside it is layer 2; `1` opens only the upload. From 1 to 8. Raising it never lifts the other archive limits. |
| `VAULT_MAX_ARCHIVE_COMPRESSION_RATIO` | `200` | An archive inside an upload that expands to more than this many times its own size is skipped, once it holds over 1 MiB. |
| `VAULT_STAGING_MAX_PENDING` | `32` | Uploads and imports in flight across the instance. A failed or finished import and a Pending Import awaiting review count only toward `VAULT_STAGING_MAX_GB`. |
| `VAULT_STAGING_MAX_ACTIVE_PER_USER` | `4` | Uploads and imports in flight for one user: being received, queued or running. Failed imports kept for a retry and Pending Imports awaiting review do not count. |
| `VAULT_STAGING_MAX_GB` | `4` | Staging disk budget. |
| `VAULT_STAGING_MIN_FREE_GB` | `1` | Minimum free disk space for staging. |
| `VAULT_SQLITE_SYNCHRONOUS` | `NORMAL` | SQLite durability mode. |
| `VAULT_SQLITE_POOL_SIZE` | `24` | SQLite connections kept open. Each holds a parsed schema and page cache (a few MiB); one reopened under load costs a schema parse per use. |
| `VAULT_LOG_LEVEL` | `INFO` | API logging level. |
| `VAULT_SLOW_REQUEST_MS` | `1000` | Log a warning for requests at or above this duration in milliseconds. Response `Server-Timing` reports total and SQL time plus SQL statement count; pair it with `X-Request-ID` when diagnosing latency. |
| `VAULT_BACKUP_RETENTION_DAYS` | `30` | Local backup retention in days. |
| `VAULT_PRINT_REQUEST_RETENTION_DAYS` | `90` | Days a declined or finished [print request](sharing.md#personal-data) is kept. From 1 to 3650. |
| `VAULT_RESTART_ENABLED` | `true` in Compose | Enables supervised restart from Settings; the app default outside Compose is `false`. |

Storage paths all default under the `/data` volume; see
[Data and host folders](#data-and-host-folders) before moving one. A database
path outside a persistent mount loses state on container replacement.

### ZIP import progress and temporary space

When you select files from a ZIP, PrintStash can unpack one file ahead
while it saves the current original. It reserves space for both files and
publishes them in order. If the second reservation would exceed the available
space, the import continues one file at a time. If a single file cannot fit,
the import still reports the error. A retry checks which originals were
already saved before unpacking any remaining files.

| Setting | Default | Effect on selected ZIP files |
| --- | --- | --- |
| `VAULT_INGESTION_BATCH_MAX_FILES` | `4` | Set to `1` to unpack one file at a time. Values of `2` or more allow at most one extra file. |
| `VAULT_INGESTION_BATCH_MAX_MB` | `512` | Maximum combined size in MiB of the unpacked files held at once. A larger pair runs in sequence. A single file over this limit is refused. |

The uploaded ZIP also uses staging space. See [Storage capacity](storage-capacity.md#admission-policy)
for the free space that PrintStash keeps in reserve.

To diagnose a slow import, check when the archive selection Job finishes
and when the last thumbnails and search results appear. These can be minutes
apart. If the originals are already saved, compare CPU and memory use during
thumbnail generation before changing the worker count. More mesh workers
cannot shorten a wait for a file to sync.

### Background work

The image's SQLite notification adapter is on by default. The image build
applies an exact-source-checked patch to the locked DBOS 3.9.0 SDK and sets
`VAULT_JOBS_SQLITE_QUEUE_NOTIFICATIONS=true`; startup verifies the patch's
manifest and adapter hash, and an incompatible or missing patch refuses to
start. A build with `--build-arg PRINTSTASH_DBOS_NOTIFICATIONS=false` keeps the
unpatched SDK and polling. Source installs poll unless patched and opted in.
This is a maintained local dependency patch, not an upstream DBOS API. A DBOS
upgrade requires reviewing and regenerating the patch.
For a disposable development environment, run `backend/scripts/experimental_dbos_notifications.py`
with that environment's `site-packages/dbos` directory; never patch a running
or shared interpreter. `uv sync` can replace the patch, so verify again after it.

Notifications wake local SQLite dispatchers after work commits and after capacity
is released. Durable claims, concurrency limits and recovery stay in DBOS. A
missed or external-process hint is recovered by a 30-second scan; dispatch failures
instead retry after 0.25 seconds, doubling to 2 seconds (with 5% jitter). This
retry delay is additional to any time spent inside a database call. Limited
queues retain their configured timed checks. PostgreSQL keeps its normal path.
Startup logs the active mode and shutdown logs per-queue wake, scan and failure
counts. To return to polling, set the runtime flag to `false` and restart; no
schema or stored-work conversion is needed. The adapter avoids polling-boost
writes while notifications are active. On a 3-CPU, 8 GB host a 60-file archive's
thumbnails finished 2.5 s sooner with notifications, and idle CPU fell from 11%
to 2% of a core.

| Variable | Default | Purpose |
| --- | --- | --- |
| `VAULT_PROCESS_ROLE` | `all` | `all` runs HTTP and every background Job; `api` serves the complete HTTP application with optional [workers](#background-work-and-workers). |
| `VAULT_API_RUNS_JOBS` | `true` | With `api`, whether the API also runs Jobs; `false` leaves them to the workers. |
| `VAULT_SHARED_STORAGE` | `false` | Confirms that all processes use the same volumes and file locks. Required for [shared deployments](#stateless-backend). |
| `VAULT_MAX_RENDER_JOBS` | one per usable CPU, no more than fit the native memory pool (640 MiB each), 1–8 | Native mesh job slots across processes sharing a local data root. Usable CPUs include the container's CPU limit (`--cpus`, `cpus:`), with positive fractional quotas rounded up to whole CPUs; the pool is `VAULT_MESH_MEMORY_BUDGET_FRACTION` of the detected memory limit. Full-pool memory claims run alone; other claims may overlap within the same budget. It is also the default number of similarity pairs verified at once (one slot shortlisting), unless `VAULT_JOBS_SIMILARITY_CONCURRENCY` is set. An explicit value also limits local AI inference in each process, which otherwise runs one per two CPUs (1–4). Set `1` to render strictly one at a time. Settings → Background work → Speed → *Models processed at once* overrides it from the UI, up to what the pool fits, and applies at once; separate worker processes apply it when they restart. |
| `VAULT_JOBS_INGEST_CONCURRENCY` | `2` | Uploads and imports committed at once. |
| `VAULT_JOBS_PERIODIC_CONCURRENCY` | `1` | Short scheduled upkeep at once: printer telemetry samples and summaries, and background-work housekeeping. They have their own lane, `periodic`, so a long library scan, backup or audit on the `maintenance` lane does not hold them back. |

Settings → Background work overrides each kind of work's concurrency at runtime,
for every process. The other `VAULT_JOBS_*` defaults are in
[configuration defaults](../backend/app/core/config.py).

For remote storage, see [Storage providers](./storage-providers.md).
The full image includes the optional storage dependencies. PostgreSQL/S3 services
are not required for a local installation. Every setting above is already wired,
with its default, in [docker-compose.advanced.yml](../docker-compose.advanced.yml)
(see [below](#advanced-deployment-every-setting-postgresql-and-s3)). For more
environment settings, see [.env.example](../.env.example); the application
defaults are defined in
[Settings](../backend/app/core/config.py).

## HTTPS and reverse proxies

Use the default deployment on a trusted network. For remote access, put it behind
your TLS reverse proxy and access controls. Edit the port mapping in
`docker-compose.yml` to bind it to localhost:

```yaml
ports:
  - "127.0.0.1:${PRINTSTASH_HTTP_PORT:-3000}:3000"
```

Replace the existing mapping; adding another port through an override may leave
the original public binding in place. Add `VAULT_SESSION_COOKIE_SECURE: "true"`
for HTTPS. Only the web port is published; nginx inside the container proxies API
requests and WebSockets. If configuring `FORWARDED_ALLOW_IPS`, trust only your
controlled proxy peers; see [Known limitations](./known-limitations.md).

The bundled nginx gzips static files and a short list of Library reads: the card
pages and their G-code revisions, the list behind **Select all matching items**,
filter counts, a Model's details, its paginated Design Version list, the
collection tree and tags. Compressing a response that holds a secret
next to text an attacker can choose lets them guess the secret from response
sizes (the BREACH attack). Those reads name no secret, and the session cookie is
`SameSite=Strict`, so another site cannot send them as a signed-in user. If your
reverse proxy compresses too, apply the same rule and leave the rest of `/api/`
alone.

That list also holds a printer's job history, the print queue, the fleet summary
and the Models in the Library sidebar. The Jobs list and **Background work** are
not on it: a failed import can quote the address it was given. See
[how a response joins the list](adr/0022-compressed-api-reads.md).

For an internet-facing installation, also set your own `VAULT_JWT_SECRET`
(`openssl rand -hex 32`) and `VAULT_SETUP_MODE: "disabled"` once setup is
complete. [docker-compose.advanced.yml](../docker-compose.advanced.yml) has all of
these wired, rotates container logs, and shows the localhost binding in a
comment. See [Security](../SECURITY.md).

## Stop, update, and troubleshoot

Run these in the install directory:

```bash
# Status and logs
docker compose ps
docker compose logs --tail=100 printstash

# Stop while preserving data
docker compose down

# Update to the selected image tag (latest unless pinned)
docker compose pull && docker compose up -d
```

Read [UPGRADE.md](../UPGRADE.md) and make a backup before updating. Check health
at `http://localhost:3000/api/v1/health` (use your chosen host/port).

### Reporting an error

When the app reports an unexpected server error, the message ends with
**Reference: …**. The API log keeps the full traceback under that reference.
Include the matching entry in a bug report:

```bash
docker compose logs printstash | grep -A40 'request_id=<reference>'
```

A message ending in **Error: …** names the code or recorded reason the app has
no sentence for; quote it as shown.

### Connecting to printers

The default bridge network reaches printers on your LAN without extra
configuration. PrintStash opens each printer connection itself, and Docker
forwards it through the host, so any printer the host can reach, the container
can reach too. Host networking is not needed.

If a printer shows as offline, open it and run **Diagnostics**:

- **Use the printer's IP address**, for example `http://192.168.1.50:7125`.
  Names ending in `.local` (`mk4.local`, `octopi.local`) are resolved with
  multicast DNS, which does not cross Docker's bridge. They work with
  [host networking](#printer-discovery-and-host-networking) or without Docker.
  The **Printer address** check names this case. Give the printer a fixed address
  with a DHCP reservation in your router so the IP does not change.
- **Turn on the printer's local network access.** Bambu printers need LAN-only
  mode, plus developer mode on recent firmware; Elegoo Centauri Carbon 2 needs
  **LAN Only**. See
  [provider support](provider-support.md) for each printer.
- **Check the route from the host.** If the printer is on another VLAN or
  subnet, or a host firewall filters forwarded traffic, test from the host
  first (`curl http://<printer-ip>:7125/server/info` for Moonraker). If the
  host cannot reach it, the container cannot either.
- **Check for a subnet clash.** Docker's networks use `172.17.0.0/16` and nearby
  ranges by default. If your LAN uses the same range, set `default-address-pools`
  in Docker's `daemon.json` to a range your LAN does not use.

### Printer discovery and host networking

PrintStash can [find printers on your network](printer-discovery.md). Docker's
default bridge network hides the announcements printers send, so there it finds
them by asking each address of a range you allow. This needs no change to your
deployment.

To hear announcements and reach printers by their `.local` names, run the
container on the host's network. This works
on Linux with the one-container `docker-compose.yml`:

1. Under `services.printstash`, add `network_mode: host` and remove the `ports`
   block.
2. Run `docker compose up -d`.
3. Open PrintStash on port `3000`. `PRINTSTASH_HTTP_PORT` no longer applies.

Host networking removes the network isolation between the container and the
host. Ports `3000`, `8000` and `1984` must be free on the host. Only `3000`
listens beyond the host itself.

Keep the bridge and allow a range when you use Docker Desktop or
`docker-compose.advanced.yml`. The services of the advanced file reach each other
through their own network, which a container on the host network leaves.

A container on a `macvlan` or `ipvlan` network sits on your LAN and hears
announcements as well.

## Advanced deployment: every setting, PostgreSQL and S3

[docker-compose.advanced.yml](../docker-compose.advanced.yml) is the reference
deployment. It runs the web UI and API as separate containers (the API image can
be swapped for the smaller `printstash-api-lite`), wires every setting on this page to a `${VARIABLE}` with its default, rotates
container logs, runs the go2rtc camera gateway as its own service, and has
opt-in PostgreSQL and SeaweedFS (S3) services. Put your
values in a `.env` file next to it (start from [.env.example](../.env.example)):

```bash
docker compose -f docker-compose.advanced.yml up -d
# Optional services, internal-only:
docker compose -f docker-compose.advanced.yml --profile postgres --profile s3 up -d
```

Include `-f docker-compose.advanced.yml` in every later Compose command, or save
it as `docker-compose.yml` in its own install directory. To build from a checkout
instead of pulling images, uncomment its two `build:` blocks and add `--build`.

Existing installations keep their data when switching between
`docker-compose.yml` and `docker-compose.advanced.yml`: both mount the same
`printstash` volume at `/data`. Back up first, stop the old stack without removing volumes,
keep the same Compose project name, and carry over custom settings and mounts.
Do not run two stacks against the same data. Moving from PostgreSQL or remote
primary storage requires a separate data migration; switching files is not one.

## Background work and workers

Imports, previews, metadata, backups, scans, search indexing and notifications
run as background Jobs. By default the API process runs them itself
(`VAULT_PROCESS_ROLE=all`), which is right for almost every installation, and
what both Compose files do without any setting. Settings → Background work
shows what is running and lets an administrator change how many Jobs of each
kind run at once.

| Topology | How | Requires |
| --- | --- | --- |
| One process (default) | Either Compose file, unchanged | SQLite or PostgreSQL |
| API plus workers | Advanced file, `--profile workers` | PostgreSQL and shared volumes |
| API without jobs | The same, with `VAULT_API_RUNS_JOBS=false` | PostgreSQL and shared volumes |

To add workers, uncomment the PostgreSQL `VAULT_DB_URL` in
`docker-compose.advanced.yml` (the API and the workers share its settings),
then set in `.env`:

```bash
VAULT_PROCESS_ROLE=api
VAULT_SHARED_STORAGE=true
# Optional: leave all background work to the workers.
VAULT_API_RUNS_JOBS=false
# How many worker containers to run (default 2).
PRINTSTASH_WORKERS=2
```

```bash
docker compose -f docker-compose.advanced.yml --profile postgres --profile workers up -d
```

A worker runs the API image with `VAULT_PROCESS_ROLE=worker` and the command
`/app/.venv/bin/python -m app.worker`. It serves no HTTP, never migrates (it
waits for the API to), and stops cleanly on `SIGTERM`. Every process mounts the
same `/data` volume, so the worker that commits an upload reads what the API
staged, and local AI Search models (`/data/ai-models`) are there for workers
embedding while indexing and for a download wherever its Job runs. A worker
refuses to start on SQLite or without `VAULT_SHARED_STORAGE=true`, saying why.

A worker waits until the API has finished first-run setup before it binds the
vault, so workers can be started together with a fresh API.

The engine keeps its own state beside the vault database (SQLite) or in the
`dbos` schema (PostgreSQL). It is disposable, not part of a backup, and rebuilt
after a restore. Tuning settings are listed in
[configuration defaults](../backend/app/core/config.py).

## Stateless backend

Every HTTP process serves the same routes. A client can sign in, send upload
chunks and finish an upload across process restarts without session affinity.
The database holds revocations, one-use socket tickets, rate limits, setup
and upload records, Jobs and printer observations. During restore, recovery
login keeps a separate attempt window in staging so the vault stays read-only.
Use the ETag returned by a read in `If-Match` on edits that support it. On
HTTP 412, fetch the current version before retrying.

The default SQLite installation keeps its exclusive process lock. Preserve
the database and data root when replacing the process. For overlapping HTTP
processes, use PostgreSQL, `VAULT_PROCESS_ROLE=api` and
`VAULT_SHARED_STORAGE=true`. Keep background work enabled unless workers run
it. Leave `VAULT_ANALYTICS_URL` empty. Run the same build with matching
settings, signing and encryption keys. Mount the same persistent data root,
staging, backup and Library paths everywhere, including when S3 holds the
managed files. The filesystem must support cross-host POSIX file locking
(`flock`) and atomic rename. The storage flag declares that guarantee.

Open camera streams, WebSockets and printer connections last for the life of
the connection. WebSockets confirm their access against the database every two
seconds, so a sign-out or a removed grant in one process ends them in all.
Reconnect and refresh after a disconnect. Supervisors reclaim
released subscriptions on reconciliation. Fleet ignores observations older
than two minutes or from an earlier printer configuration.

Schedule upgrades, restores and storage cutovers in a maintenance window.
Drain traffic and stop other processes before replacing the database or
changing the schema. A busy vault can return HTTP 503 with `Retry-After`.
All accounts still belong to one vault. Use separate databases, keys and
storage roots for independent customer vaults.

## Other Compose files

| File | Purpose |
| --- | --- |
| **`docker-compose.yml`** | **Recommended.** One container with web UI and full API, SQLite, no configuration. |
| `docker-compose.advanced.yml` | Every setting wired; separate web UI and API containers; opt-in PostgreSQL, S3 and [workers](#background-work-and-workers). |
| `deploy/manual-testing/compose.yml` | Maintainer release-testing stack. |
| `deploy/minio-migration/compose.yml` | One-release helper for old bundled MinIO data; see [MinIO migration](./minio-migration.md). |


## Derivative processing controls

Settings → Background work provides independent administrator controls for mesh
metadata/previews, G-code metadata/embedded thumbnails, and binary G-code
toolpaths. Optional multi-angle previews default to disabled; ordinary thumbnails remain enabled. Deployment defaults are:

| Environment variable | Default |
| --- | --- |
| `VAULT_DERIVATIVES_MESH_ENABLED` | `true` |
| `VAULT_DERIVATIVES_GCODE_ENABLED` | `true` |
| `VAULT_DERIVATIVES_TOOLPATH_ENABLED` | `true` |
| `VAULT_DERIVATIVES_PREVIEWS_ENABLED` | `false` |
| `VAULT_DERIVATIVES_PREVIEWS_INCLUDE_POLES` | `false` |

Settings → Previews offers one thumbnail (the default), four consistent oblique
views, or oblique views plus top and bottom. Multi-angle views render in the
same pass as the cover, at the Image quality setting, and need mesh
processing enabled. Changing the angle selection
regenerates existing view sets in the background. Single-thumbnail mode hides
existing extra views without deleting them.

A saved Boolean overrides the environment; **Use the server's default** clears it.
The controls persist in the application database and take effect in running API
and worker processes without restarting. Configure matching deployment defaults
on every process. The advanced Compose file shares these variables with workers.

Disabling retains existing outputs and lets an admitted producer finish. It
blocks subsequent attempts, retries, regeneration and audit repairs for that
group. Re-enabling discovers eligible missing work through the bounded source;
it preserves retry budgets and deliberate cancellations. Similar Models has its
own settings. ASCII toolpaths continue to use the Artifact's text directly.

Optional qualified GPU execution, settings and device exposure are described in [compute deployment](compute.md).


### Using a GPU

There is one image. It carries the GPU runtime and uses a GPU only when the
container is handed one, so no separate image is built or pulled. With no device
it runs on the CPU exactly as before. Hand a device in the way your platform
expects (Compose, Unraid, CasaOS and Umbrel examples are in
[compute deployment](compute.md) and the catalogue templates):

- NVIDIA: the NVIDIA Container Toolkit with `NVIDIA_DRIVER_CAPABILITIES=all`.
- Intel and AMD on Linux: `/dev/dri`; the entrypoint joins its render group.
- WSL2: `/dev/dxg` and `/usr/lib/wsl`; the image sets the Mesa D3D12 variables.

Two budgets keep the GPU and the machine from being overcommitted, and both can
be set per deployment: `VAULT_COMPUTE_MEMORY_MB` caps the estimated device memory
the compute broker may use (default 1024), and `VAULT_MESH_MEMORY_BUDGET_FRACTION`
(default 0.5) with `VAULT_EMBEDDING_MEMORY_BUDGET_FRACTION` (default 0.25) cap the
share of system RAM native mesh work and resident AI models may hold.

`VAULT_COMPUTE_BACKEND=auto|vulkan|opengl` selects the native graphics backend;
auto uses Mesa OpenGL/D3D12 on WSL. The default
`VAULT_COMPUTE_RENDER_POLICY=qualified` requires measured operation receipts.
`preview` enables bounded hardware evaluation for the administrator's visual
review, without asserting quality or speed. `VAULT_COMPUTE_MODE=cpu` overrides it.
Settings → GPU shows whether the API can reach a device and which operations are
placed on it. Public ingestion response shapes are unchanged.
