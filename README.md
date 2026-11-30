<div align="center">

<a href="screenshots/printstash-logo-dark.gif#gh-dark-mode-only"><img src="screenshots/printstash-logo-dark.gif" alt="PrintStash logo" height="160" /></a><a href="screenshots/printstash-logo-light.gif#gh-light-mode-only"><img src="screenshots/printstash-logo-light.gif" alt="PrintStash logo" height="160" /></a>

### Manage your prints from file to finish.

Import models, save slicer settings, manage prints, and estimate costs in one self-hosted library.

[![Release](https://img.shields.io/github/v/release/xiao-villamor/PrintStash?style=flat&label=Release&labelColor=252c36&color=414b5b)](https://github.com/xiao-villamor/PrintStash/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/xiao-villamor/PrintStash/ci.yml?branch=main&style=flat&label=CI&labelColor=252c36)](https://github.com/xiao-villamor/PrintStash/actions/workflows/ci.yml)
[![Docker on GHCR](https://img.shields.io/badge/Docker-GHCR-414b5b?style=flat&labelColor=252c36&logo=docker&logoColor=white)](https://github.com/xiao-villamor/PrintStash/pkgs/container/printstash)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-414b5b?style=flat&labelColor=252c36)](./LICENSE)
[![Core: stable](https://img.shields.io/badge/Core-Stable-225b48?style=flat&labelColor=252c36)](#project-status--roadmap)
[![Integrations: beta](https://img.shields.io/badge/Integrations-Beta-714b27?style=flat&labelColor=252c36)](#printer-compatibility)

[**Watch the Film**](#launch-film) · [**Get Started**](#quick-start) · [**Documentation**](https://www.printstash.org/en/docs/) · [**Releases**](https://github.com/xiao-villamor/PrintStash/releases) · [**Contributing**](#contributing)

<a href="screenshots/02-model-detail.png">
  <img src="screenshots/02-model-detail.png" alt="A Model's 3D preview beside its recommended G-code, slicer settings, and printer actions" width="960" />
</a>

</div>

## Launch Film

A 45-second look at the unified model library, G-code previews, cost estimates, and print queue.

https://github.com/user-attachments/assets/39876cf8-8745-4298-8772-dff682bf04b4

## Quick Start

You need **Docker with the Compose plugin**, an AMD64 or ARM64 host, and space
for your files. Start with **1 GB RAM**; 2 GB or more helps with large meshes.
The default is one container, SQLite, and a persistent volume at `/data`.

> [!WARNING]
> Use a trusted network and restrict access during setup: **the first registered
> account becomes the administrator**. For remote access, configure [TLS and access controls](https://www.printstash.org/en/docs/getting-started/installation/#reverse-proxy-with-tls).

```bash
mkdir -p printstash && cd printstash
curl -fsSL https://raw.githubusercontent.com/xiao-villamor/PrintStash/v0.15.1/docker-compose.yml -o docker-compose.yml
printf 'PRINTSTASH_VERSION=0.15.1\n' > .env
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

- **Library:** Collections, tags, filters, favorites, saved views, and multipart
  models. Optional [AI search](https://www.printstash.org/en/docs/guides/ai-search/)
  supports local models and compatible inference servers.
- **Imports:** Upload files and archives (ZIP, 7z, RAR, TAR), index folders or NAS in place, and review
  [browser captures](https://www.printstash.org/en/docs/guides/browser-capture/).
  Remote sources are read-only; mounted folders can accept new files without
  overwriting originals.
- **Previews and revisions:** View meshes and G-code layers, compare slicer
  settings, mark tested revisions, and open files in your slicer.
- **Printers and queues:** Monitor temperatures, send G-code, control prints,
  and queue copies across printer groups. Actions depend on the integration.
- **Materials and history:** Filament profiles, print outcomes, time and cost
  tracking, plus optional [Spoolman](https://github.com/Donkie/Spoolman) integration.
- **Production costing:** Save per-piece estimates for STL and G-code files using filament or spool prices, print time, and printer operating costs. Reuse margin and tax templates across Models.
- **Backups and access:** Verified backups, file audits, trash recovery, library
  export, user permissions, API keys, and OIDC/SSO.
  **Library source originals need separate backups.**

**PrintStash does not slice models or verify that G-code is safe for your printer.**
STL, 3MF, OBJ, GLB/glTF, PLY, Rhino 3DM, FBX, STEP/STP, DXF, G-code, and `.bgcode` are accepted; DXF has no preview,
and BGCODE conversion has [limits](https://www.printstash.org/en/docs/reference/known-limitations/#files-and-previews).
Print queues use plain-text G-code. Material or nozzle mismatches block
automatic routing; unknown material state does not.

## Screenshots

<details>
<summary>Library, G-code revisions, and printers</summary>

| Model Library | G-code Revisions | Printer Management |
| --- | --- | --- |
| [![Library with Collections, filters, favorites, and model previews](screenshots/01-vault-overview.png)](screenshots/01-vault-overview.png) | [![G-code revisions with needs-test and known-good labels](screenshots/04-artifact-compare.png)](screenshots/04-artifact-compare.png) | [![Moonraker printer showing print progress, temperatures, and controls](screenshots/05-printer-live.png)](screenshots/05-printer-live.png) |

### Demo

![PrintStash library, Model details, revisions, and printer workflow](screenshots/00-demo-v010.gif)

Screenshots use demonstration data. The GIF shows an earlier version of the interface.

</details>

## Printer Compatibility

**Moonraker/Klipper is the primary integration.** All providers below support
status, upload/start, and pause/resume/cancel. Uploads use plain-text G-code
unless noted.

| Integration | Status | Capabilities and limits |
| --- | --- | --- |
| **Moonraker / Klipper** | Stable | Remote files, matching print history, measured filament use |
| **Elegoo Neptune 4 / Pro / Plus / Max** | Via Moonraker | Dedicated setup preset |
| **Bambu LAN** | Beta | External-job history; file recovery depends on the printer cache. No remote file listing |
| **PrusaLink** | Beta | Local FDM; remote files and validated `.bgcode` upload. No Prusa Connect |
| **OctoPrint / OctoPi** | Beta | Remote files |
| **Elegoo Centauri Carbon / Carbon 2** | Beta | No file listing or history import. Carbon 2 upload unconfirmed on hardware |

Hardware validation is limited, especially for beta integrations; automated tests
are not printer certification. Check the [printer guide](https://www.printstash.org/en/docs/guides/printers/)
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

**PrintStash 0.15.1** includes multi-plate 3MF browsing, additional model and
archive formats, clearer library and multipart workflows, and preview
recovery on older NAS kernels. See the [release notes](CHANGELOG.md#0151)
for details and [GitHub Releases](https://github.com/xiao-villamor/PrintStash/releases)
for available images.

**Stable today:** the library, G-code revisions with known-good tagging, backups and restore,
and the one-container Docker deploy on SQLite. **Beta:** the printer integrations marked Beta
in [Printer Compatibility](#printer-compatibility), meaning Bambu LAN, PrusaLink, OctoPrint and
the Elegoo Centauri Carbon models.

**Upgrading to 0.15.1:** take a verified backup, stop all API and worker
processes, and upgrade them together on the same image. Allow
background processing to refresh changed previews and metadata. Keep the
previous image and pre-upgrade backup for rollback.
Read the [0.15.1 upgrade instructions](UPGRADE.md#0151-notes), including the
additional steps for installations on older releases.

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md) for development and contribution guidelines.
[Report bugs](https://github.com/xiao-villamor/PrintStash/issues),
[discuss ideas](https://github.com/xiao-villamor/PrintStash/discussions), or help
with translations, documentation, and printer testing.

## Security

Report vulnerabilities through [SECURITY.md](./SECURITY.md).

## License

[GNU AGPL-3.0](./LICENSE).

## Trademark

PrintStash is the name and mark of this self-hosted, open-source project,
published at [xiao-villamor/PrintStash](https://github.com/xiao-villamor/PrintStash)
and [printstash.org](https://www.printstash.org). It is not affiliated with,
endorsed by, or connected to any separately hosted service using the same name.
Services reusing the name should clearly distinguish themselves from this project.
