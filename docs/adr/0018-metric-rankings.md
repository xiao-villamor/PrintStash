# Cut library-sized rankings on the server

Four Statistics metrics have one row per Model or collection. The page shows eight rows, but it used to download all of them and sort in the browser. The [ranking read](../../backend/app/modules/analytics/metric_ranking.py) now sorts and cuts on the server.

## Ask for the cut

The API and saved scripts read these metrics whole, so a default limit would silently drop rows from them. A caller asks with `limit`. Panels that add up or search every row, such as the material choices, keep reading the full report.

## Send the totals beside the rows

The table shows each row's share of the whole and a bar against the leader. Eight rows cannot tell either. The answer carries the number of groups and the sum and maximum of the ranked measure, always over every group the caller may see, whichever column sorted the cut.

## Decide names in Python

The analytics store holds ids. Names live in the application database, change without a projection and must not leak, so the store cannot sort by them. The server reads the names of the ranked ids in batches and picks the first ones. The key approximates the browser's order: case and accents aside, punctuation before digits before letters, and "v9" before "v10". SQLite and PostgreSQL collations disagree with each other and with the browser, so neither sorts here. Alphabets with their own rules, such as Swedish, can differ from the browser in which names make the cut.

Copying names into the analytics store would save this lookup. It would also show an old name until the next projection.

## Rank unnamed groups last

Prints outside a collection and Models deleted since the last projection have no name and follow every named group. The store cannot know which ids lost their name, so the read takes one more row than asked and widens eightfold while too few of the rows have a name.

## Read fifty for a table with sortable headers

The [rankings](../../frontend/src/components/statistics/catalog-rankings.tsx) read the first 50 rows. A library with no more groups than that has the whole ranking and sorts without another request, as before. In a larger one each order is its own request, because its leaders may be rows that were never sent. Dashboard panels keep one saved order and read the eight rows they draw.
