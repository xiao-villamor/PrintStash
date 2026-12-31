# Check search access by key

Every search asks, for each passage that holds the word, whether the reader may open the passage's Subject and every Subject whose text it includes. The [access clause](../../backend/app/modules/search/access.py) used to compare each passage with a list of all visible Subjects.

SQLite builds a temporary index for such a list. PostgreSQL does not, so it read the whole list again for every matching passage. In a library of 5,000 Models one common word took five seconds or more, and in one of 100,000 it did not finish in three minutes.

## Look up one Subject at a time

The clause now looks up the passage's own Subject by its key and checks that it is live. For a reader who is not an administrator, it also checks that the Subject's collection is one the reader can open. That set of collections is computed once per statement. The same SQL runs on both databases.

The check on the collection is wrapped in `coalesce`. This has two purposes:

- An item without a collection gives an unknown answer instead of "no". The clause also asks whether any contributor is **not** visible, where an unknown answer would let private text through.
- PostgreSQL would otherwise turn the check into a join and could read the collections again for every passage. Inside `coalesce` it keeps them in a hash table.

Library filters follow the same rule: the Models that match a filter are computed once per statement and kept in a hash table. Without statistics, PostgreSQL used to run the whole filter again for every passage, which took ten seconds or more with only 500 Models.

The search also reads the passages of a results page directly by their keys. It used to join them to the reader's whole scope, which PostgreSQL could also read once per result when it had no statistics.

The filter on the Subject type uses `coalesce` as well. Without it, SQLite prefers the index that starts with the type and reads nearly every passage in the library instead of the few it has keys for.

## Alternatives

- **Compare against the same list, but hashed.** PostgreSQL only hashes a list it expects to fit in memory. With default settings the limit is near 130,000 Subjects, so the largest libraries would fall back to the slow plan.
- **A PostgreSQL-only statement.** Two versions of an access rule can drift apart.
- **A new index.** The keys already have one.

## Consequences

The cost of a search follows the number of passages that hold the word, whoever is asking. A reader of a very small part of a very large library pays for that: PostgreSQL could start from their few items before, and now checks every match. With 100,000 Models, a common word takes such a reader about 0.3 seconds instead of 0.1. With 5,000 there is no difference.

The Model rule exists in two forms: the list in `accessible_live_model_ids_stmt` and the lookup here. A [test](../../backend/tests/integration/modules/search/test_access.py) compares them for an administrator, a viewer and an inactive user. [Another](../../backend/tests/integration/postgres/test_search_ranking.py) counts the rows a PostgreSQL search reads.
