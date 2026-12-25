# Read a whole Library selection in large, slim pages

**Select all matching items** used to follow the card pages one after another, at most 100 full cards at a time. The browser threw away almost everything it received. `GET /api/v1/models/browse/selection` now answers only what a batch action needs: each item's id, name and edit version, its collection and its tags.

## Use the same listing as the cards

The read lives next to the card pages in the [Library browse projection](../../backend/app/modules/library/model_views/browse.py). Both open the same listing, so filters, saved views, search, folder scope, permissions and trash cannot differ between what a person sees and what they select. [Shared tests](../../backend/tests/_browse_selections.py) read every filter both ways and require the same items. A new filter fails them until it has a case.

The refresh rule is also the same. A continuation survives a library scan, and an access change or a search ranked by relevance ends it with `browse_refresh_required`.

## Order by kind and id

A selection has no visible order. Following the order on screen would sort the whole view again for each page. Ordered by kind and id, each page starts after the last item and stops early.

The cursor of a card page and the cursor of a selection are different types. Neither read accepts the other's.

## Send 10,000 items at a time

One answer for a library of 110,000 items would be about 15 MB of JSON, held whole by the server and again by the browser. Pages of 10,000 are about 1.4 MB, or 130 KB compressed, and each has its own short database snapshot. The browser can show progress, stop between pages and continue after a lost connection from the last page it received. A streamed answer would keep one snapshot open for as long as the slowest connection takes, and a dropped one would start again.

The size also keeps one page's ids below the 32,766 values SQLite accepts in a statement. Tag names are looked up in groups of the same size. Collections and tags are named once per page and referred to by id.

## Stop at 250,000 items

The browser keeps every selected item until the batch action ends. At 110,000 items that is about 20 MB. A view of more than 250,000 items, twice the largest supported library, is refused at its first answer with a message that asks to narrow the filters.
