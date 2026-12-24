# Declare container images in one Bake file

[docker-bake.hcl](../../docker-bake.hcl) is the only list of images. A person, a pull request, Deep CI and a release all build its targets with Docker Buildx. Before, the release workflow repeated each image's name, digest, output and tag, and Deep CI described the API image a second time. Adding an image meant editing about six places.

## Read the list, do not copy it

The [release script](../../scripts/container_images.py) asks `docker buildx bake --print` which images the `publish` group holds. The release workflow tags what that returns. Every published target also needs an entry in the script's `SMOKES`. A target without one stops the release, because an image nobody started must not receive a tag.

## Push first, tag after the check

Each architecture builds on its own native runner and pushes images without a tag. The script starts every image by digest. Only then does the workflow join both architectures under a shared tag. Emulating ARM64 on one runner would be simpler, but DuckDB and the Rust kernels compile from source.

Bake adds its provenance to the build metadata by default. That exceeds Linux's limit for one environment variable, so the release build leaves it out of the metadata. The images keep their provenance.

## Build the web image without its tests

The web image used to type-check the whole frontend. It has no test files, so every script that imported one broke the image after CI had passed. The image now only bundles the application. CI type-checks the same commit and builds this image on each pull request that changes the frontend.

## Use the same images everywhere

Kubernetes runs ordinary OCI images. The API and web images already hold one service each, so a cluster needs no separate build. The single-container image stays the default for Compose and container dashboards.

[Image tests](../../backend/tests/repo/test_container_images.py) and [workflow tests](../../backend/tests/repo/test_ci_workflows.py) hold these rules.
