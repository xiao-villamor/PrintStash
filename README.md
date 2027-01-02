<div align="center">

<a href="screenshots/printstash-logo-dark.gif#gh-dark-mode-only"><img src="screenshots/printstash-logo-dark.gif" alt="PrintStash logo" height="160" /></a><a href="screenshots/printstash-logo-light.gif#gh-light-mode-only"><img src="screenshots/printstash-logo-light.gif" alt="PrintStash logo" height="160" /></a>

### From model library to printer

A self-hosted 3D printing workspace. Keep models from local folders, NAS, and S3 in one library, preview meshes and G-code, plan costs and filament, and send tested revisions to your printers.

[![Release](https://img.shields.io/github/v/release/xiao-villamor/PrintStash?style=flat&label=Release&labelColor=252c36&color=414b5b)](https://github.com/xiao-villamor/PrintStash/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/xiao-villamor/PrintStash/ci.yml?branch=main&style=flat&label=CI&labelColor=252c36)](https://github.com/xiao-villamor/PrintStash/actions/workflows/ci.yml)
[![Docker on GHCR](https://img.shields.io/badge/Docker-GHCR-414b5b?style=flat&labelColor=252c36&logo=docker&logoColor=white)](https://github.com/xiao-villamor/PrintStash/pkgs/container/printstash)
[![License: Elastic-2.0](https://img.shields.io/badge/License-Elastic--2.0-414b5b?style=flat&labelColor=252c36)](./LICENSE)
[![Core: stable](https://img.shields.io/badge/Core-Stable-225b48?style=flat&labelColor=252c36)](#project-status--roadmap)

[**Quick Start**](#quick-start) · [**Documentation**](https://www.printstash.org/en/docs/) · [**Releases**](https://github.com/xiao-villamor/PrintStash/releases) · [**Contributing**](#contributing)

</div>

https://github.com/user-attachments/assets/62b11a85-ad33-407d-8043-fc969ba361d6

## Quick Start

You need **Docker with the Compose plugin**, an AMD64 or ARM64 host, and space
for your files. Start with **1 GB RAM**; 2 GB or more helps with large meshes.
The default is one container, SQLite, and a persistent volume at `/data`.

> [!WARNING]
> Use a trusted network and restrict access during setup: **the first registered
> account becomes the administrator**. For remote access, configure [TLS and access controls](https://www.printstash.org/en/docs/getting-started/installation/#reverse-proxy-with-tls).

```bash
mkdir -p printstash && cd printstash &&
release_url=$(curl -fsSL -o /dev/null -w '%{url_effective}' https://github.com/xiao-villamor/PrintStash/releases/latest) &&
release_tag=${release_url##*/} &&
printf '%s\n' "$release_tag" | grep -Eq '^v[0-9]+[.][0-9]+[.][0-9]+$' &&
curl -fsSL "https://raw.githubusercontent.com/xiao-villamor/PrintStash/$release_tag/docker-compose.yml" -o docker-compose.yml &&
printf 'PRINTSTASH_VERSION=%s\n' "${release_tag#v}" > .env &&
docker compose up -d
```

Open **[http://localhost:3000](http://localhost:3000)** (or your server's IP),
create the administrator account, and upload a model. There are no default
credentials. To index a folder or NAS, [mount it inside the container](https://www.printstash.org/en/docs/guides/shared-volumes/#mount-a-folder-into-docker)
and add it under **Settings → Library sources**.

The example pins the Compose file and container image to the same release.
Check [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases/latest)
for the latest published version. The `latest` image can include unreleased
changes. See [installation options](https://www.printstash.org/en/docs/getting-started/installation/)
for ports, PostgreSQL, remote storage, and SSO. Existing installations should
read the [upgrade notes](#project-status--roadmap) first.

## Features

- **Build your library.** Upload files and archives (ZIP, 7z, RAR, TAR),
  review [browser captures](https://www.printstash.org/en/docs/guides/browser-capture/),
  and [index existing files in place](docs/library-sources.md). Organize models
  with collections, tags, favorites, and saved views. Optional
  [AI search](https://www.printstash.org/en/docs/guides/ai-search/) supports local
  models and compatible inference servers.
- **[Slice in PrintStash](docs/slicers.md#slice-in-printstash).** Connect your own
  OrcaSlicer installation to prepare an STL, preview its toolpath and save a
  Revision against the original Design Version. Slicing is optional.
- **Keep track of what works.** Preview meshes and G-code layers, compare slicer
  settings, and mark known-good revisions for the next print.
- **Plan and run prints.** Estimate per-piece material and machine costs, reuse
  margin and tax templates, and queue copies across printer groups. Track print
  outcomes and filament use. Printer actions vary by integration.
- **Run it on your own infrastructure.** Manage access with user permissions,
  API keys, and OIDC. Use verified backups, file audits, and trash recovery.
  Keep separate backups of originals on Library sources.

**Review G-code for your printer before you print.** A successful slice cannot
verify the safety of a machine's macros or physical setup.
STL, 3MF, OBJ, GLB/glTF, PLY, Rhino 3DM, FBX, STEP/STP, DXF, G-code, and `.bgcode` are accepted; DXF has no preview,
and BGCODE conversion has [limits](https://www.printstash.org/en/docs/reference/known-limitations/#files-and-previews).
Print queues use plain-text G-code. Material or nozzle mismatches block
automatic routing; unknown material state does not.

## Printer Compatibility

**Moonraker/Klipper is the primary integration.** All providers below support
status, upload/start, and pause/resume/cancel. Uploads use plain-text G-code
unless noted.

| Integration | Printers | Capabilities and limits |
| --- | --- | --- |
| **Moonraker / Klipper** | Any Klipper printer whose Moonraker API is reachable, such as Voron, RatRig, QIDI, the Creality K2 family and Anycubic with Rinkhals | Remote files, print history, measured filament use |
| **Elegoo Neptune 4** | Neptune 4, Pro, Plus and Max | Connects through Moonraker with its own setup preset |
| **Bambu LAN** | Bambu Lab printers in LAN Only and Developer Mode | Choose AMS feeds on A1, A1 mini, P1P, P1S, X1C and X1E. Syncs G-code and 3MF files under `/cache`. External-job file recovery depends on the cache; remote deletion is unavailable |
| **PrusaLink** | Prusa printers running PrusaLink, such as MK4, XL, MINI and Core One | Remote files and validated `.bgcode` upload. No Prusa Connect or SLA |
| **OctoPrint / OctoPi** | Any printer connected to OctoPrint, including Marlin printers such as the Ender 3 and Prusa MK3 | Remote files; history from each file's latest run |
| **Elegoo Centauri** | Centauri Carbon and Carbon 2 | Upload and print history. No file listing. Carbon 2 upload unconfirmed on hardware |

PrintStash can [find printers on your network](docs/printer-discovery.md) and fill in
their address.

Automated tests run against emulators and are not printer certification, so
supervise the first print on a new printer or firmware. Check the [printer guide](https://www.printstash.org/en/docs/guides/printers/)
for setup, firmware limits, and unsupported actions.

## Documentation

See the [repository guides](docs/README.md) for deployment and operator references.

| Topic | Guides on printstash.org |
| --- | --- |
| Installation | [Setup](https://www.printstash.org/en/docs/getting-started/installation/) · [First run](https://www.printstash.org/en/docs/getting-started/first-run/) · [Upgrading](https://www.printstash.org/en/docs/guides/upgrading/) |
| Library | [Folders and NAS](https://www.printstash.org/en/docs/guides/shared-volumes/) · [Multipart models](https://www.printstash.org/en/docs/guides/multipart-models/) |
| Printing | [Printers](https://www.printstash.org/en/docs/guides/printers/) · [OrcaSlicer](https://www.printstash.org/en/docs/guides/user-guide/#skip-the-manual-upload-the-orcaslicer-hook) |
| Storage | [Provider support](https://www.printstash.org/en/docs/guides/storage-providers/) · [Backups](https://www.printstash.org/en/docs/guides/backup-and-restore/) · [Data safety](https://www.printstash.org/en/docs/guides/data-safety/) |
| Access | [Users and permissions](https://www.printstash.org/en/docs/guides/users-and-access/) |
| Development | [Developer guide](https://www.printstash.org/en/docs/contributing/development/) · [API](https://www.printstash.org/en/docs/reference/api/) |

## Project Status & Roadmap

**PrintStash 0.19.0 on `main`** takes G-code from your slicer, shows what a
free printer can start now, and adds finish photos, failure alerts, a Telegram
bot, printer discovery and incremental backups. See the
[0.19.0 changelog](CHANGELOG.md#0190) and
[GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases) for
published images.

**Stable today:** the library, G-code revisions with known-good tagging, backups and restore,
and the one-container Docker deploy on SQLite. Available printer actions depend on the
integration; see [Printer Compatibility](#printer-compatibility).

**Planning an upgrade to 0.19.0?** Verify a backup and upgrade all API and
worker processes together. See the [0.19.0 upgrade instructions](UPGRADE.md#0190-notes);
from 0.16.0 or earlier, also read the [0.17.0 notes](UPGRADE.md#0170-notes).

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md) before opening a pull request. Code
contributions require an issue a maintainer has accepted first.
[Report bugs](https://github.com/xiao-villamor/PrintStash/issues),
[discuss ideas](https://github.com/xiao-villamor/PrintStash/discussions), or help
with translations, documentation, and printer testing.

## Security

Report vulnerabilities through [SECURITY.md](./SECURITY.md).

## License

PrintStash is source-available under the [Elastic License 2.0](./LICENSE)
(ELv2). You may use, copy, modify, and self-host it, including inside your
business. You may not provide PrintStash to third parties as a hosted or
managed service, or remove or circumvent its license keys and notices.

Releases up to 0.16.0 remain available under the GNU AGPL-3.0 they were
released with.

## Trademark

PrintStash is the name and mark of this self-hosted, source-available project,
published at [xiao-villamor/PrintStash](https://github.com/xiao-villamor/PrintStash)
and [printstash.org](https://www.printstash.org). It is not affiliated with,
endorsed by, or connected to any separately hosted service using the same name.
Services reusing the name should clearly distinguish themselves from this project.
