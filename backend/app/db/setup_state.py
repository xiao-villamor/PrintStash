"""Read the installation state without creating a configuration row."""

from sqlmodel import Session, select

from app.db.models import SystemConfig, User


def is_configured(session: Session) -> bool:
    """True once the setup wizard has run *and* at least one user exists.

    Both checks matter: if the DB is wiped but a stale ``system_config`` row
    survives somehow, we still surface the wizard.
    """
    config = session.get(SystemConfig, 1)
    if config is None or config.configured_at is None:
        return False
    has_user = session.exec(select(User.id).limit(1)).first() is not None
    return has_user


def external_libraries_enabled(session: Session) -> bool:
    """Master opt-in switch for NAS folder mirroring. Off by default."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.external_libraries_enabled)


def spoolman_enabled(session: Session) -> bool:
    """Master opt-in switch for the Spoolman integration. Off by default."""
    config = session.get(SystemConfig, 1)
    return False if config is None else bool(config.spoolman_enabled)
