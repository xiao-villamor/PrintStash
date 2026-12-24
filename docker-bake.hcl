variable "REGISTRY" {
  description = "Registry and namespace, such as ghcr.io/owner. Empty names the images for the local Docker."
  default     = ""
}

variable "TAG" {
  description = "Tag of every image."
  default     = "local"
}

variable "DIGEST_ONLY" {
  description = "Push untagged images, so a tag can wait until the digest passes its smoke test."
  type        = bool
  default     = false
}

variable "CACHE_ARCH" {
  description = "Architecture of the GitHub Actions layer cache. Empty uses only the builder's own cache."
  default     = ""
}

variable "SOURCE" {
  description = "Repository the images link to."
  default     = "https://github.com/xiao-villamor/PrintStash"
}

variable "REVISION" {
  description = "Commit the images are built from."
  default     = ""
}

variable "VERSION" {
  description = "Release or channel the images report."
  default     = ""
}

function "tags" {
  params = [image]
  result = [
    REGISTRY == "" ? "${image}:${TAG}" :
    DIGEST_ONLY ? "${lower(REGISTRY)}/${image}" :
    "${lower(REGISTRY)}/${image}:${TAG}"
  ]
}

function "labels" {
  params = [title, description]
  result = {
    "org.opencontainers.image.title"       = title
    "org.opencontainers.image.description" = description
    "org.opencontainers.image.licenses"    = "Elastic-2.0"
    "org.opencontainers.image.source"      = SOURCE
    "org.opencontainers.image.revision"    = REVISION == "" ? null : REVISION
    "org.opencontainers.image.version"     = VERSION == "" ? null : VERSION
  }
}

function "cache_from" {
  params = []
  result = CACHE_ARCH == "" ? [] : [
    for target in ["api", "api-lite", "unified"] :
    "type=gha,scope=printstash-${target}-${CACHE_ARCH}"
  ]
}

function "cache_to" {
  params = [target]
  result = CACHE_ARCH == "" ? [] : [
    "type=gha,scope=printstash-${target}-${CACHE_ARCH},mode=max,ignore-error=true"
  ]
}

group "default" {
  targets = ["unified"]
}

group "publish" {
  targets = ["api", "api-lite", "frontend", "unified"]
}

target "_image" {
  output = [DIGEST_ONLY ? "type=image,push-by-digest=true,name-canonical=true,push=true" : "type=docker"]
}

target "api" {
  description = "API with every optional capability"
  inherits    = ["_image"]
  context     = "backend"
  args        = { PRINTSTASH_VARIANT = "full" }
  tags        = tags("printstash-api")
  labels      = labels("PrintStash API", "PrintStash API and background work, with every optional capability")
  cache-from  = cache_from()
  cache-to    = cache_to("api")
}

target "api-lite" {
  description = "API without browser capture, STEP and GPU support"
  inherits    = ["_image"]
  context     = "backend"
  args        = { PRINTSTASH_VARIANT = "lite" }
  tags        = tags("printstash-api-lite")
  labels      = labels("PrintStash API lite", "PrintStash API without browser capture, STEP and GPU support")
  cache-from  = cache_from()
  cache-to    = cache_to("api-lite")
}

target "frontend" {
  description = "Web interface and proxy to the API"
  inherits    = ["_image"]
  context     = "frontend"
  tags        = tags("printstash-frontend")
  labels      = labels("PrintStash web", "PrintStash web interface and proxy to the API")
  cache-from  = cache_from()
}

target "unified" {
  description = "Everything in one container"
  inherits    = ["_image"]
  context     = "backend/unified"
  contexts = {
    api-image      = "target:api"
    frontend-image = "target:frontend"
  }
  tags       = tags("printstash")
  labels     = labels("PrintStash", "Self-hosted 3D printing workspace in one container")
  cache-from = cache_from()
  cache-to   = cache_to("unified")
}
