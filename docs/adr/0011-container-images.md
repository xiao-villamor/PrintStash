# Declare container images in one Bake file

[docker-bake.hcl](../../docker-bake.hcl) is the only list of images. A person, a pull request, Deep CI and a release all build its targets with Docker Buildx. Before, the release workflow repeated each image's name, digest, output and tag, and Deep CI described the API image a second time. Adding an image meant editing about six places.

## Read the list, do not copy it

The [release script](../../scripts/container_images.py) asks `docker buildx bake --print` which images the `publish` group holds. The release workflow tags what that returns. Every published target also needs an entry in the script's `SMOKES`. A target without one stops the release, because an image nobody started must not receive a tag.

## Push first, tag after the check

Each architecture builds on its own native runner and pushes images without a tag. The script starts every image by digest, all at once, because the checks take longer than a cached build. Each check therefore owns its containers, volumes and ports. The script prints one log per image and lets every check finish, so one run names every broken image. Only then does the workflow join both architectures under a shared tag. Emulating ARM64 on one runner would be simpler, but DuckDB and the Rust kernels compile from source.

Bake adds its provenance to the build metadata by default. That exceeds Linux's limit for one environment variable, so the release build leaves it out of the metadata. The images keep their provenance.

## Build the web image without its tests

The web image used to type-check the whole frontend. It has no test files, so every script that imported one broke the image after CI had passed. The image now only bundles the application. CI type-checks the same commit and builds this image on each pull request that changes the frontend.

## Compile once

Almost all of a build without a cache goes to DuckDB, OpenDAL, SQLite and the Rust kernels, which seldom change. DuckDB alone takes about 23 minutes on an amd64 runner, so the build jobs allow two hours. These rules keep an ordinary build from compiling them:

- **They are built when they change, not when we release.** [Image layers](../../.github/workflows/image-layers.yml) runs on `main` when one of their inputs changes. It saves the layers to the `printstash-cache` package, two tags per architecture. Releases, nightlies, Deep CI and developers' machines only read them, so no application build can replace or evict them.
- **They are not in the GitHub Actions cache.** That one holds 10 GB for the whole repository and drops the least used entries. Release v0.17.1 found none of these layers there. Python packages stay in it, and only `main` saves them: a copy per pull request had filled most of it.
- **The compilers have an exact base.** `python-builder` and `rust-builder` name a digest. A tag moves with each Debian rebuild, and each move compiled DuckDB again. The images people run keep the moving tag, so they still receive Debian's fixes. Change the digests together with the Python or Rust version.
- **System programs sit below the application.** The single container used to install Nginx and FFmpeg after copying PrintStash, so each commit installed them again. `_system` adds them to the Python packages, and `_api-on-system` runs the API's own final steps on top.

We did not publish DuckDB as an image of its own. Every build would then need a tag that exists before the version it names, and a fork or an offline checkout could not build at all. With a cache, a missing or private package only prints a warning, and the build compiles what it needs.

## Use the same images everywhere

Kubernetes runs ordinary OCI images. The API and web images already hold one service each, so a cluster needs no separate build. The single-container image stays the default for Compose and container dashboards.

[Image tests](../../backend/tests/repo/test_container_images.py) and [workflow tests](../../backend/tests/repo/test_ci_workflows.py) hold these rules.
