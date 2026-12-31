# Read a screen of cards at once

A Library card with G-code shows one revision and says how its prints ended. Each card used to read the full Model and its print history, so a screen of 100 cards sent 200 requests. The cards of a screen now share one read, `GET /api/v1/models/browse/card-revisions`.

## Keep it beside the page, not in it

The page of cards is read for every filter, sort and refresh, and most of its Models have no G-code on screen. The [card revision read](../../backend/app/modules/library/model_views/card_revisions.py) is separate, like the one for thumbnails, so the page costs the same as before and the cards ask only when they are near view. The [browser side](../../frontend/src/features/library/card-revisions.ts) waits 50 ms to gather the cards that enter together. One batch holds at most 100.

A trashed Model, a Model outside the reader's collections, a Model without G-code and an id that never existed are all simply absent from the answer. Naming the reason would reveal which Models exist. Print outcomes go to administrators only, as the print history does. Another reader gets `null`, which the card shows as unavailable and never as "Not printed yet".

## Count every print

The card used to count the 50 newest prints of the whole Model. A recommended revision whose prints were older than those of another revision therefore said "Not printed yet". The server now counts every print of the revision on the card. The groups keep their order, with the latest print first.

## Refresh with the page

The revision of the Library already advances when a print starts or ends, a G-code revision changes, or a Model is edited, deleted or restored. An open tab checks it every ten seconds, on focus and after a reconnect. When it moved, the [refresh](../../frontend/src/components/library-browser/use-library-refresh.ts) swaps the page and then reads the cards on screen again in one batch. A print recorded in this tab refreshes its card at once.

## Read the Model when it is needed

Sending to a printer needs every revision of the Model, so the first use of **Print** reads it. The button shows progress on a slow connection. A cached Model that lacks the revision on the card is read again first. Download needs only the file on the card.

Cards no longer fill the cache that the inspector opens from. Pointing at a card, its **Print** button or **Open full page** for a moment starts that read, as it already did for the card itself. Loading every Model of a screen for the one that may be opened was the cost this decision removes.

The [API tests](../../backend/tests/integration/api/v1/models/test_browse.py), the [card tests](../../frontend/src/features/library/__tests__/card-revisions.test.tsx) and the [browser test](../../frontend/tests/e2e/library-card-reads.spec.ts) cover these rules.
