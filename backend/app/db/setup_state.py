"""Read the installation state without creating a configuration row."""

from sqlmodel import Session, select

from app.db.models import SystemConfig, User


def is_configured(session: Session) -> bool:
    """True once the setup wizard has run *and* at least one user exists.

    Both checks matter: if the DB is wiped but a stale ``system_config`` row
    survives somehow, we still surface the wizard.
    """
    # This is a read-only predicate. In particular, first-run setup calls it
    # before validating/provisioning a remote root; creating the singleton here
    # would leave durable config behind when provisioning fails.
    config = session.get(SystemConfig, 1)
    if config is None or config.configured_at is None:
        return False
    has_user = session.exec(select(User.id).limit(1)).first() is not None
    return has_user
