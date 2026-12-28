# Read a Library page from where it starts

A Library page used to list every Model and multipart set the person can see, sort them all and return 100. At 100,000 Models each page took about a second of processor time, and so did the next one. A page is now read from its position in an index, or from the few cards that match.

## Cut each kind on its own

A view mixes Models and multipart sets in one order: value with missing values last, then value, kind and id. [One owner](../../backend/app/modules/library/model_views/browse_entries.py) takes the next cards of each kind from its own table, starting at the cursor, and merges the two short lists. A database cannot stop early inside a sorted union, and it can inside each side.

The order and the contents of a cursor are unchanged, so a cursor handed out before an upgrade continues afterwards.

## Walk the dates or collect the matches

An index can answer "newest first" in two ways, and each is slow where the other is fast:

- **Walk the dates** and test each card until the page is full. It is right when most cards match. For a person who can open one small folder it walks the whole library: 223 ms for four cards.
- **Collect the matches** and sort them. It is right when few match: 0.04 ms for the same four cards. For the whole library it is the old behaviour.

SQLite keeps no statistics about a PrintStash database, so its planner cannot tell the two apart. The view can, because the number of matches is counted on the first page and carried in the cursor. Up to 20,000 matches are collected, and more are walked. A search ranked by relevance is always collected. An administrator's whole library or single folder is always walked, because an index holds exactly those cards in order.

The other orders, by name, print results, cost, time and filament, have no index. They still sort every matching card. For those the folder check uses one list of live folders instead of a lookup per card, which also lets PostgreSQL share the cards among its workers.

## Count by folder

The total is needed once per view. Cards are counted per folder in an index first, and each folder is then checked once for the Trash or for access. Tags, favorites, materials and other filters that list the matching Models are counted from that list instead.

## Show a set once

Collapsing sets hides a Model when a set in the same listing offers it. Everything keeps its own queries, so this choice costs nothing to a person who does not use it.

- **A page** asks each Model it meets whether a listed set holds it. A Model that no set uses costs one index lookup. With 5 sets among 100,000 Models the first page takes 59 ms against 35 ms for Everything, and later pages take the same as before. With 1,000 sets holding 30,000 choices it takes about 110 ms. The cost follows the number of choices: with 25,000 folders and 11,500 sets holding 65,000, it takes 0.4 s against 0.15 s, and the tree 0.7 s against 0.4 s.
- **The tree** needs a number for every folder on screen. Asking every Model made it four times slower. It counts Everything, then subtracts the Models it finds by starting from the sets. It tests those Models for the Trash in a second step: in the first, the test made the planner walk every live Model instead of looking up the few that a set holds.

A text search hides nothing, because a part must be found by its name.

## Three indexes

Models and multipart sets each have an index by date. It ends with the folder, which lets a card's folder be tested without reading the card. Without that last column SQLite prefers a folder index and sorts everything again. For Models it replaces a narrower date index.

Models also have an index by folder, which counts a view and reads one folder. The same index on multipart sets saved at most 5 ms with 10,000 sets, so it was left out.
