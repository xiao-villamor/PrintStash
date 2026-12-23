# Observer

Decides after each user action whether what the user sees and what is stored are right.
It holds its own model of what the user did and imports nothing from `frontend/src` or
`backend/app`. Whoever chooses the actions, a script or a random generator, uses the same
three calls.

```ts
const observer = await observeInstallation(installation, page);
const action = observer.record({ do: "delete", models: ["gear"] }, "done");
const verdict = await observer.check();
```

- `record(intent, outcome)` says what the user asked for and how it ended for them:
  `done`, `refused`, `lost` (the response never arrived) or `doubtful` (the page may have been
  out of date, so the product may refuse the action if it says so). An [intent](world.ts) is plain
  data, so a journey can be stored and replayed. Use `look` for anything that must change
  nothing: opening a page, going back, reloading, cancelling a dialog.
  Pass `"colleague"` as a third argument for what somebody else did.
- `retry(action, outcome)` says that the user repeated an action. It must not take effect twice.
- `check()` waits for the installation to settle and gives one of three verdicts.

`observeInstallation` attaches to the page's browser context. Call it after the user signed
in and call `close` at the end. Check after each action for the most precise report. Several
actions may be recorded before a check, and then a notice for one can hide the silence of
another.

| Verdict        | Meaning                                                                                                 |
| -------------- | ------------------------------------------------------------------------------------------------------- |
| `agrees`       | Every view matches the model. `judged` lists what was compared, because not every page can be read.     |
| `disagrees`    | The product is wrong. Each discrepancy has a kind, a subject and the expected and found values.         |
| `inconclusive` | The installation did not settle, a service did not answer or the browser is gone. Nothing is forgotten. |

If only the page kept a check from settling, `unended` names the request that has had no answer
for 10 s, or those that the page goes on making. Otherwise it is null, as it is while a file is
sent, which may take any time.

After `disagrees`, what is stored becomes the new starting point, so a stored defect is
reported once. A page that stays wrong is reported at every check.

## Views

| View    | Read from                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| API     | Models with their fields, cover, source, Revisions and trashed files, collections with their description, tags and cover, Trash, saved views, documents with their text or bytes, multipart sets with their parts and cover, and every file downloaded and hashed again (the explorer does that at the end of each journey). All of it as the administrator, and what each other person is given with a session of their own. |
| Printer | The commands in the emulator's log and the bytes of the files it holds. With registered printers also what each does, its history, and the bytes at the time of each command.                                                                                                                                                                                                                                                 |
| Page    | The accessibility tree of the user's page: cards, folders, counts, sidebar, Trash rows, the fields and Revisions of a Model, the tags and description of a collection, documents, multipart sets, and whether the page lets its reader edit. `alerts` and toasts about an error or a warning are recorded as they appear.                                                                                                     |
| Reload  | The same address in a second tab, which gets a copy of the session storage. The user's own tab is not disturbed.                                                                                                                                                                                                                                                                                                              |

[observer.ts](observer.ts) and [judge.ts](judge.ts) decide, and take the views as an argument.
[installation-views.ts](installation-views.ts) reads them from an installation of the
[harness](../harness/README.md).

Uncaught errors, console errors and failed requests come from the browser. A failed request
is handled if a notice appeared after it began or if the same request later succeeded.
[redact.ts](redact.ts) removes credentials, cookies and tokens from everything kept. Headers
and cookies are never read, and of all bodies only the error code of an answer 409.

One refusal is part of the product's contract. The read of thumbnails is answered 409
`browse_refresh_required` when what the user may see changed meanwhile. It is accepted once the
same page has read the Library's list again, or has left the Library. Any other 409 is judged
like every failed request, and so is this one if the page does nothing about it. More than ten
of them in one check are a finding, even if the page never settles.

## What each person may see

An administrator sees everything. Anybody else sees what is in the collections that were granted to
them, with their own favorites and saved views. A grant may reach what is inside a collection, and
the best of several counts. [people.ts](people.ts) works that out from the grants.

`compareAccess` holds it against what the public API gives each person with their own session. More
than they may see is `exposed` and less is `withheld`, for Models, collections, documents, multipart
sets and the Trash of each. That includes something the administrator is not listed, and something in
Trash that is given as live. The observer also asks as that person for everything that they were not
listed, by its address: a Model, each of its files, its cover and documents, the readme and picture of
a collection, a document and its file, a multipart set, and what is in Trash. Any answer is `exposed`.
Only 403 and 404 refuse. Any other error is `api-error`, because it says nothing about the right.

The name of a hidden Model in a set that they may see is `exposed` where the product names its
members. The name of a part is text of the set, so it is none. The list of sets and a set by its address
ask for the same right, so one that is listed and does not open is `withheld`. A role that the
observer does not know is `api-error` too, because no expectation can be worked out from it.

`record({ do: "come-in", person }, "done")` says who is at the browser from then on. Every page must
then show what that person may see and nothing of whoever was there before. A collection inside one
that they may not see stands at the top. The page also shows whether they may edit, which must match
their role.

## Which thing is which

Documents, multipart sets and what is in Trash are told apart by their id. A name decides only about
something that was just made, whose id nobody knows yet. So a document that is gone is reported even if
another one has its name, and so is one that is in the Library and in Trash at once.

## When the installation has settled

There is no fixed wait. All of these must hold before and after the views are read, and no
page may begin a request in between:

1. No Job is queued, running or interrupted, system Jobs included. Maintenance that only a
   schedule starts, such as retention, is not waited for: after a start it takes many seconds,
   and what it breaks is still seen by the next check. If it fails, that is reported, even
   beside a refused or lost action.
2. No derived output of a file is pending, queued or running. A finished upload has some of
   these for a moment before a Job exists for them, so an empty list of Jobs is not enough.
3. No page waits for a request.

If settled views disagree, they are read again until they have disagreed for `patienceMs`
(5 s) while settled, because a page draws after its answer arrives. Only then is the product
blamed. `isLasting` may say that no patience helps against what was found, and then 1 s is enough. If that point is not reached within `timeoutMs` (60 s), the check is inconclusive. A
read of the API that takes more than 15 s is asked for once more within the same check. If that
is too slow as well, the check is inconclusive.

An answer that is an error is reported at once as `api-error`, even if the next read would
succeed, because no patience makes it right. What the check had to judge is judged by the next
one. Only a 404 is read again, and only if a page began a request meanwhile, which may have
deleted what was asked for.

A page learns of its own user's actions at once, and of anybody else's from a periodic
refresh, seen 5 to 12 s later in the Library. An open Model was not seen to follow within 15 s. If somebody else acted, pass `outdated`: then only the page loaded again
must show what is stored.

## A page that is not drawn

The Library, a Model and Trash each have facts that a drawn page must show, such as the count
of the Library or the name of a Model. A page that still lacks one when the patience ends is
`page-incomplete`, whether it is blank, a skeleton or half drawn. A page with an alert has
told its user, and a Model that is not stored owes nothing. The page loaded again follows the
same rule.

## A read of something the user deleted

A page may ask once more for a Model, file or collection that its user has deleted, and be
answered 404. That is no discrepancy while the page is right. It is one if the user sees an
error for it (`needless-error`), or if the page stays on the Model or collection after a
deletion that succeeded (`page-disagrees`). While the user cannot know whether the deletion
worked, or after they go back to that address, the page may say that it does not exist.

The same holds for a look-up of a collection by its path or id and for a read of its children,
with two limits. The old address of a collection that was renamed is not deleted, so a 404 for
it is reported. So is a look-up of a collection that a colleague deleted, because nobody told
the user. These are two failures: what was expected tells them apart, so an open case of one
never excuses the other.

## Printers and prints

If printers are registered, the world has a `workshop`: the printers, and every print that was
asked for or began by itself. [workshop-judge.ts](workshop-judge.ts) compares it with the
emulators and the API, and [workshop-facts.ts](workshop-facts.ts) reads the pages.
[Printing](../explorer/printing/README.md#what-is-expected) says what is expected, and how long
the queue and a lost printer may take.

## After a lost response

Two worlds are possible until a check: the action took effect in full, or not at all.
Anything between them is `half-applied`. The open page cannot know which, so for that check
it may show the whole state from before. The page loaded again must show what is stored.

An action on several things, `{ do: "all", parts }`, may stop between them. Any of its parts may
then have taken effect, each in full, but a part that needs an earlier one only after it: a
Model returns from Trash only once it is there.

## After a print

A print that the user started and that ended well makes one file good: the file of that print, in its
Model, unless its user has judged it. The same bytes in another Model or in another Revision stay as
they are. Each print counts once, so a later "Needs test" or "Unmarked" must be saved.

## The same file twice

Stored bytes never make a second Model. If the user uploads the same file again on purpose,
the Model that holds it may keep one copy or gain another. If that Model is in no collection,
it is put in the one asked for; otherwise it stays where it is. A Model with a mesh is known
by its mesh, so G-code that only such Models hold may also begin a Model of its own. A `retry`
may add nothing.

## What it cannot see

- A wrong value that appeared and was corrected before the installation settled.
- Anything but text and state in the accessibility tree: layout, colours, thumbnails, the 3D
  view, focus and motion.
- The content of a page it has no reader for, such as Search or Statistics. `judged` then has
  no `page` entry. With filters, a page is only checked for Models and collections that do not
  exist, and its sidebar for the branches that hold a favorite if that is the only filter. A
  search text does not change the sidebar, which must then be whole.
- Models beyond those a long page has drawn, except by their count.
- Where one tag of a Model ends on its page: the words of its tags are compared.
- Share links, and print history without registered printers.
- What a person without the rights of an administrator may see of printers. Nobody grants it to them, so
  the workshop is judged by what the administrator is given.
- What the page shows of the covers of Models and collections. They are judged by what is stored.
- What a multipart set held that was in Trash before the observer began.
- What the page shows of the description and cover of a multipart set, and of a text with
  formatting. These are judged by what is stored.
- Whether the cover of a Model or of a multipart set is the picture that was uploaded, because the
  product makes another file of it. Later changes of that file are seen.
- What the page shows of the notes and tags of a file, of trashed files and of saved views. These
  are judged by what is stored. Of the source, the page is only asked whether there is one, and
  the filters of a saved view are not judged at all.
- A description of a collection on its page if it is formatted. Plain text is compared.
- A printer that is switched off: its emulator cannot be read, so the check is inconclusive.
- Two Models with the same name as different targets of an action.
- Requests that the page itself cancelled, and whether a notice says the right thing.
- The pages of a person who is not at the browser. Only what the public API gives them is judged.
- Pages in a language other than English.

## Tests

`pnpm test:e2e:observer` runs a Library journey against a real installation and checks the
browser evidence. The verdicts are tested without a browser in `tests/repo/observer.test.ts`,
with one wrong and one right view for each kind of discrepancy, those about people in
`observer-people.test.ts`, those about documents in `observer-documents.test.ts` and those about
multipart sets in `observer-sets.test.ts`. `observer-api.test.ts` covers what is asked for and which
answers refuse.
