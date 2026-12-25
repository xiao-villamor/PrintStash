"""SQL visibility for Subjects and every contributor before retrieval is scored."""

from sqlalchemy import (
    Integer,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    select,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Session, col

from app.db.models import (
    SENTINEL_MODEL_HASH,
    Collection,
    Document,
    Model,
    MultipartModel,
    SearchDependency,
    SearchPassage,
    SearchProjectionRequest,
    User,
)
from app.db.scopes import live
from app.modules.identity.rbac import (
    accessible_collection_ids_stmt,
    accessible_live_model_ids_stmt,
)
from app.modules.search.dependencies import SUBJECT_MODELS


def visible_subjects(session: Session, user: User):
    collections = accessible_collection_ids_stmt(session, user)
    models = accessible_live_model_ids_stmt(session, user)
    if not user.is_active:
        models = models.where(false())
    statements = [
        models.with_only_columns(
            literal("model").label("kind"), *models.selected_columns
        )
    ]
    for kind, table in (
        ("collection", Collection),
        ("document", Document),
        ("multipart_model", MultipartModel),
    ):
        statement = select(literal(kind).label("kind"), col(table.id))
        statement = statement.where(live(table))
        if not user.is_active:
            statement = statement.where(false())
        elif not user.is_superuser:
            owner_collection = table.id if table is Collection else table.collection_id
            statement = statement.where(col(owner_collection).in_(collections))
        statements.append(statement)
    return union_all(*statements).cte()


def in_set(value, ids):
    """Compute the set once per statement; a missing value is outside it."""
    return func.coalesce(value.in_(ids), false())


def _live_subject_ids(table):
    statement = select(table.id).where(live(table))
    if table is Model:
        statement = statement.where(Model.hash != SENTINEL_MODEL_HASH)
    return statement


def _subject_in_scope(kind, id, source, collections):
    """Look one Subject up by its key; the scope is never listed per passage."""
    cases = []
    for subject_type, table in SUBJECT_MODELS.items():
        statement = _live_subject_ids(table).where(table.id == id)
        if collections is not None:
            owner = table.id if table is Collection else table.collection_id
            statement = statement.where(in_set(owner, select(collections.c[0])))
        cases.append((kind == subject_type.value, statement.correlate(source).exists()))
    return case(*cases, else_=false())


def visible_passage_ids(session: Session, user: User):
    return select(col(SearchPassage.id)).where(visible_passage_clause(session, user))


def visible_passage_clause(session: Session, user: User):
    """Correlate visibility to the caller's passage rows, including small result sets."""
    if not user.is_active:
        return false()
    return _passage_visibility(
        session,
        None
        if user.is_superuser
        else accessible_collection_ids_stmt(session, user).cte(),
    )


def indexable_passage_ids(session: Session):
    """Instance-consented background indexing includes only live contributors.

    This is not a user authorization scope. Interactive retrieval must continue
    to use visible_passage_ids with its freshly authenticated principal.
    """
    return select(col(SearchPassage.id)).where(_passage_visibility(session, None))


def _passage_visibility(session: Session, collections):
    owner_visible = _subject_in_scope(
        SearchPassage.subject_type,
        SearchPassage.subject_id,
        SearchPassage,
        collections,
    )
    if session.get_bind().dialect.name == "postgresql":
        dependencies = func.jsonb_array_elements(
            cast(SearchPassage.access_dependencies_json, JSONB)
        ).table_valued("value")
        kind = dependencies.c.value.op("->>")(0)
        id = cast(dependencies.c.value.op("->>")(1), Integer)
    else:
        dependencies = func.json_each(
            SearchPassage.access_dependencies_json
        ).table_valued("value")
        kind = func.json_extract(dependencies.c.value, "$[0]")
        id = func.json_extract(dependencies.c.value, "$[1]")
    dependency_visible = _subject_in_scope(kind, id, dependencies, collections)
    hidden_dependency = (
        select(literal(1))
        .select_from(dependencies)
        .where(~dependency_visible)
        .correlate(SearchPassage)
        .exists()
    )
    # A removed relationship can leave otherwise-authorized text in an old
    # passage. Hide that text until the durable source change is projected;
    # live owner/contributor permission checks above remain mandatory too.
    dirty_owner = (
        select(col(SearchProjectionRequest.id))
        .where(
            col(SearchProjectionRequest.source_kind) == SearchPassage.subject_type,
            col(SearchProjectionRequest.source_id) == SearchPassage.subject_id,
        )
        .correlate(SearchPassage)
        .exists()
    )
    dirty_dependency = (
        select(col(SearchDependency.id))
        .join(
            SearchProjectionRequest,
            and_(
                col(SearchProjectionRequest.source_kind)
                == SearchDependency.source_kind,
                col(SearchProjectionRequest.source_id) == SearchDependency.source_id,
            ),
        )
        .where(
            col(SearchDependency.subject_type) == SearchPassage.subject_type,
            col(SearchDependency.subject_id) == SearchPassage.subject_id,
        )
        .correlate(SearchPassage)
        .exists()
    )
    return and_(owner_visible, ~hidden_dependency, ~dirty_owner, ~dirty_dependency)


def passage_in_scope(allowed_ids):
    """Preserve an arbitrary ID set while allowing indexed candidate lookups.

    An IN subquery can enumerate every visible passage even when the outer
    ranker or response has only a few candidates. Correlation keeps any LIMIT,
    DISTINCT or join inside the supplied scope and permits predicate pushdown.
    """
    scope = allowed_ids.subquery()
    return (
        select(literal(1))
        .select_from(scope)
        .where(scope.c[0] == SearchPassage.id)
        .correlate(SearchPassage)
        .exists()
    )
