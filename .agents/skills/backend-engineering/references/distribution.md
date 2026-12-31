# Distribution and packaging

PrintStash ships two deployments. Decide where a dependency lives, and how the
API finds it, from this page before touching an image or Compose file.

- **All-in-one image** (`backend/unified/`, published as `printstash`) with
  [docker-compose.yml](../../../../docker-compose.yml). This image is the
  product's setup: one container, one port, one `/data` volume, every
  dependency installed, started and wired with working defaults.
- **Advanced stack** ([docker-compose.advanced.yml](../../../../docker-compose.advanced.yml)).
  Splits the same parts into services, wires every setting to a variable, and
  offers alternatives behind profiles. Maintainer stacks live under `deploy/`.

Every image is a target of [docker-bake.hcl](../../../../docker-bake.hcl), and
workflows read its `publish` group. Declare a build there, never in a workflow
step. [Add an image](../../../../CONTRIBUTING.md#build-or-add-a-container-image)
lists the steps.

## The default compose stays frozen

`docker-compose.yml` is the zero-friction path: downloaded alone, no `.env`, no
file from a checkout, no profile, one service. Keep it that size. A new
dependency goes into the all-in-one image, never into this file as a second
service, a profile, a bind-mounted config or a variable the operator must set.
Wiring a variable here overrides the image's default, so leave image-owned
settings to the image. `test_default_compose.py` and
`test_unified_container.py::TestUnifiedCompose` hold this shape.

## Classify the dependency

| Kind | Test | All-in-one image | Advanced stack | How the API finds it |
| --- | --- | --- | --- | --- |
| **Sidecar** | PrintStash needs it to do its own job, only PrintStash talks to it, and the operator never chooses which one. Examples: nginx, the go2rtc camera gateway. | Bundled and supervised, on by default | Its own service, on by default, on a private network | A `VAULT_*` setting the deployment sets: image `ENV`, or the advanced default pointing at the service. Empty opts out. |
| **Alternative backend** | Replaces something the image already does locally. Examples: PostgreSQL, S3 (SeaweedFS), workers. | Not bundled; SQLite, local storage and in-process Jobs are the defaults | Opt-in profile | A `VAULT_*` setting the operator sets |
| **External service** | The operator already runs it and shares it with other tools. Examples: ntfy, Spoolman, printers, an OIDC provider. | Never bundled | Never a public Compose service; `deploy/manual-testing` may run one to exercise the integration | Settings, stored in the database, per channel or instance |

External services stay external because their value is the shared instance:
Moonraker must report from the same Spoolman, and a phone must reach the same
ntfy. A bundled copy would be a second, disconnected instance that needs its own
published port and persistence.

## Keep the seam env-driven

The API reads one setting and connects. It never detects which deployment it
runs in. The deployment is the adapter: the unified `Dockerfile` installs the
sidecar and sets its setting to the loopback address, and the advanced stack
runs the service and sets the setting to its service name. A sidecar address is
deployment configuration: trust it like `VAULT_DB_URL`. Keep every address the
sidecar opens for a user, such as a camera source, under the user-input network
policy.

## Bundle a sidecar

- **Pin one release** for both deployments, by digest, and assert the match in a
  repository test. Install it as [below](#install-a-dependency).
- **Supervise it** from `backend/unified/run.sh`. Any process exit stops the
  container, so Compose restarts every service and the migrations.
- **Listen on loopback only.** Port 3000 is the container's only non-loopback
  listener; `test_image.py` enforces it.
- **Contain untrusted input.** A sidecar that parses network media or other
  outside input runs as its own reserved identity, never `PUID:PGID`. It gets a
  scrubbed environment and no capabilities. The API entrypoint closes the data
  roots to other identities, so it cannot read `/data`.
- **Keep it stateless**, or keep its state behind the API under `/data`. Bake
  its config into the image read-only.
- **Mirror it in the advanced stack** with no file from a checkout: inline
  configuration, `read_only`, no published port, and a network shared only with
  the API.
- **Account for the image cost** in the PR: measure the added size. Hardware
  drivers belong in the image when the sidecar uses them.

## Install a dependency

Take the first option that fits:

1. **apt**, when Debian ships an adequate version: FFmpeg, nginx, tini, the
   VA-API drivers. Dependencies resolve themselves, libraries match the base,
   and security fixes arrive on rebuild. Versions float, so two builds can
   differ slightly.
2. **`COPY --from=<image>@sha256:…`**, only for a statically linked binary: Go
   binaries usually are, as are Rust binaries built for musl. Examples: go2rtc
   in the unified `Dockerfile`, `uv` in `backend/Dockerfile`. Pin by digest,
   share the pin with any Compose service that runs the same release, and run
   the binary in a `RUN` step (`go2rtc -version`) so the build fails when it
   cannot execute on our base.
3. **Build from source** in a builder stage on our own base when there is no
   adequate package and no static binary. Examples: `bgcode`, SQLite and the
   DuckDB baseline in `backend/Dockerfile`, built on
   `python:3.14.10-slim-trixie` so they link against the runtime's glibc and
   libraries.

A dynamically linked binary always comes from one of these three, never copied
from another distribution or base image, even with its libraries: across musl
and glibc it may not run, and nothing patches the copied libraries. The image
installs FFmpeg with apt rather than taking the musl-linked FFmpeg from the
Alpine-based go2rtc image.

Update `docs/deployment.md`, the operator guide for the feature, `.env.example`
and the changelog with the deployment change.
