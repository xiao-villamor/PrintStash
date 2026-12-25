# Read the related rows once when a Library filter names a state

The Library asks which Models have a print that ended in a given state, and which have an open similar pair. The browse count, the page, the facets and the collection tree all repeat that predicate.

## No statistics to rely on

PrintStash never runs `ANALYZE`, so SQLite plans without knowing how many rows share a value. It rates an index on `print_jobs.state` as highly as the one on `print_jobs.model_id`. An `EXISTS` correlated on the Model then walked every completed print once per Model. The open pairs of [similar Models](../../backend/app/modules/similarity/projections.py) had the same shape through their review state. PostgreSQL has statistics and plans both forms of the outcome filter as the same semi join. For the pairs it compared every Model with every candidate, because a Model can be either end of a pair.

Running `ANALYZE` would hide the problem until the next restore or upgrade, and it changes the plan of every other read. A composite index would cost a migration and a write on every print. A predicate that does not depend on the Model leaves no wrong index to choose.

## Which shape to use

A filter on a closed set of states selects the Model ids once and tests membership. The [print filters](../../backend/app/modules/library/model_views/filters.py) without an outcome keep the correlated `EXISTS`: only the Model index matches them, and a reader with few Models does not pay for the whole print history.

The [outcome filter tests](../../backend/tests/integration/modules/library/model_views/test_print_outcome_filter.py) and the [similar pair tests](../../backend/tests/integration/modules/similarity/test_projections.py) count SQLite instructions with and without statistics while the library grows.
