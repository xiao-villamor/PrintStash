"""Keep the environment's secrets away from hosts that only a restored backup names.

An empty setting falls back to the environment, so a restored host could receive a
secret that belongs to another one. After a restore that lost credentials, a secret
column holds ``WITHHELD`` instead of nothing: the environment is not asked for it, and
the service has no host, so no client is built. The reasoning is in
docs/adr/0008-restored-secrets.md.

Entering a secret replaces the mark. Clearing the setting removes it, which is how an
administrator accepts the secret of the environment.
"""

from dataclasses import dataclass

from app.core.config import settings
from app.db.models import SystemConfig

WITHHELD = ""


@dataclass(frozen=True)
class Service:
    """Settings that say where a service is, and the secrets that go there."""

    target: tuple[str, ...]
    secrets: tuple[str, ...]

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(self.target + self.secrets)


SIGN_IN = Service(("oidc_issuer_url",), ("oidc_client_secret",))
VAULT_S3 = Service(("s3_bucket", "s3_endpoint_url"), ("s3_access_key", "s3_secret_key"))
BACKUP_S3 = Service(
    ("backup_s3_bucket", "backup_s3_endpoint_url"),
    ("backup_s3_access_key", "backup_s3_secret_key"),
)
SERVICES = (SIGN_IN, VAULT_S3, BACKUP_S3)

Target = tuple[str, ...]


def environment_target(service: Service) -> Target | None:
    """Where the environment alone puts the service."""
    return _target(service, None)


def configured_target(service: Service, config: SystemConfig | None) -> Target | None:
    """Where a server puts the service, unless a restore put it there unconfirmed."""
    if config is not None and _marked(service, config):
        return None
    return _target(service, config)


def environment_holds(service: Service) -> bool:
    return all(getattr(settings.frozen, name) for name in service.secrets)


def applies(service: Service, config: SystemConfig) -> bool:
    """Whether the service must stay disconnected until its secret is entered."""
    return _marked(service, config) and not (
        environment_holds(service)
        and _target(service, config) == environment_target(service)
    )


def hides(name: str, config: SystemConfig) -> bool:
    """Whether a secret of the environment must not be shown as saved."""
    return any(
        name in service.secrets and applies(service, config) for service in SERVICES
    )


def overlay(service: Service, config: SystemConfig) -> dict[str, object]:
    """What a withheld service adds to the runtime settings: no secret and no host."""
    if not applies(service, config):
        return {}
    disconnected = dict.fromkeys(service.secrets, "")
    if service is not VAULT_S3:
        disconnected |= dict.fromkeys(service.target, "")
    return dict(disconnected)


def published(service: Service, config: SystemConfig) -> dict[str, object]:
    """The runtime settings of a service after an administrator edited it."""
    current = {
        name: getattr(config, name) or getattr(settings.frozen, name)
        for name in service.target + service.secrets
    }
    return current | overlay(service, config)


def vault_is_s3(config: SystemConfig) -> bool:
    """Whether a configuration of an earlier release keeps the Vault in S3."""
    return (config.storage_backend or settings.frozen.storage_backend) == "s3"


def _marked(service: Service, config: SystemConfig) -> bool:
    if service is VAULT_S3 and config.storage_provider:
        return False
    return any(getattr(config, name) == WITHHELD for name in service.secrets)


def _target(service: Service, config: SystemConfig | None) -> Target | None:
    """The bucket and endpoint, or the issuer. ``None`` if the first is not set."""
    values = tuple(
        str(
            (config is not None and getattr(config, name))
            or getattr(settings.frozen, name)
        ).rstrip("/")
        for name in service.target
    )
    return values if values[0] else None
