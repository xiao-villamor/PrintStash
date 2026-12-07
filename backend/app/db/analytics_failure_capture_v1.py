"""Keep failure classification edits in the transactional analytics outbox."""

from sqlalchemy import DDL, Connection

_NAME = "ps_analytics_print_failures_v1"
_ACTIONS = (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD"))


def _capture(row: str) -> str:
    return (
        "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
        f"VALUES ('print_job', {row}.job_id, 1, 0) "
        "ON CONFLICT (fact_kind, subject_id) "
        "DO UPDATE SET revision = analytics_changes.revision + 1"
    )


def install(connection: Connection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(
            DDL(f"""
            CREATE FUNCTION {_NAME}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'INSERT' THEN
                    {_capture("NEW")};
                ELSIF TG_OP = 'DELETE' THEN
                    {_capture("OLD")};
                ELSIF NEW.category IS DISTINCT FROM OLD.category THEN
                    {_capture("NEW")};
                END IF;
                RETURN NULL;
            END $$;
        """)
        )
        connection.execute(
            DDL(
                f"CREATE TRIGGER {_NAME} AFTER INSERT OR UPDATE OR DELETE ON print_failures "
                f"FOR EACH ROW EXECUTE FUNCTION {_NAME}()"
            )
        )
        return
    for action, row in _ACTIONS:
        changed = "WHEN NEW.category IS NOT OLD.category " if action == "UPDATE" else ""
        connection.execute(
            DDL(
                f"CREATE TRIGGER {_NAME}_{action.lower()} AFTER {action} ON print_failures "
                f"FOR EACH ROW {changed}BEGIN {_capture(row)}; END"
            )
        )


def uninstall(connection: Connection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON print_failures"))
        connection.execute(DDL(f"DROP FUNCTION IF EXISTS {_NAME}()"))
        return
    for action, _ in _ACTIONS:
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME}_{action.lower()}"))
