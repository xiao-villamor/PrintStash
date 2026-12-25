# Explorer

Lets a generator use the Library and the printers as a person would, in a real browser and a real
installation, while the [observer](../observer/README.md) judges every step.

```bash
node scripts/explore.ts --generator seeded --seed 7 --budget 10m --out DIR
node scripts/explore.ts --replay DIR/result.json --out OTHER_DIR
node scripts/explore.ts --reduce DIR/result.json --budget 10m --out OTHER_DIR
node scripts/explore.ts --corpus --out OTHER_DIR
```

The first explores. `--replay` does the steps of a result once and says whether the stored
discrepancy was found again, was not found, or another one was. It is found again only if
exactly the same steps end in the same failure. If a [known finding](#known-findings) excuses
it, it was still found again, and the message names that finding. If a step is not possible any
more, there is no verdict. [`--reduce`](#reduce-a-failure) gives back the shortest journey, and may also be
written as `--replay DIR/result.json --shorten`. [`--corpus`](#corpus) repeats every case that
was kept.

The journey offers the steps that are possible now, with a weight for each, and the generator
only picks one. All generators therefore share the actions, the observer and a reset of the
installation before each journey. `--journeys` and `--length` (8 steps) limit a run. The budget
begins once the first installation is up. While the user works in one installation, another is
made ready.

`--domain` says what to explore: `library`, which is the default, [`printing`](printing/README.md)
or `all`.

Journeys in the Library begin in turn from each of these, and twice as often from `lived-in`, or
from one of them with `--start`. The starts of the other domains are in their own README.

| Start      | What the Library holds                                                                    |
| ---------- | ----------------------------------------------------------------------------------------- |
| `lived-in` | A nested collection, a Model with two files, a description and tags, and things in Trash. |
| `stocked`  | Three Models and two collections.                                                         |
| `empty`    | Nothing.                                                                                  |

| Exit code | Meaning                                                                                                                                        |
| --------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| 0         | Nothing new found in N actions. It is not a proof that nothing is wrong.                                                                       |
| 1         | A discrepancy that is not written down, or a stored one that a replay found again.                                                             |
| 2         | No verdict: a journey had none twice, for no reason of the page, somebody stopped the run, no page was judged or something could not be ended. |

`result.json` holds the commit, whether the checkout had changes, the seed, the generator's
version, the start state, the shortest sequence with what was expected and observed, the time
to the first discrepancy and the speed. `checks` says how many checks judged a fact on the
page and how many judged none. `trialsUsed` says how many combinations of start, act and trouble
were tried, and `looks` how many actions changed nothing.

`shown` says how often the shortest sequence ended in the same failure when the run played it
again: `{ "times": 2, "of": 2 }`. A run does that up to twice, only after it found something and
in the time that is left of its budget, so a run that finds nothing pays nothing. An `of` of 0
says that there was no time. A replay shows nothing again, because it is one itself. Three of three
still takes `--reduce`.

The message and `result.json` also say what does not change the exit code:

- `known` and `cases` count the known findings and the open cases that were met, and `excused`
  holds the steps and the discrepancies of each time.
- `repeated` holds the first attempt at each journey that had no verdict and was played again,
  with the reason and how the second attempt ended.
- `besides` is what else went wrong in the step that found something, such as a page that could
  not be loaded again.
- `said` is what the pages told their user and were told in that journey, with the step: each
  notice, each change that was asked for with its status, and each answer with an error. A
  finding that does not repeat has no other witness.

`unclosed` is what the run could not end or remove. A discrepancy may come before the first step,
while the start is prepared. Its `sequence` is then empty. It can be replayed and reduced like any
other, but a replay that does not meet it is no verdict, because no step was there to provoke it.

## A page that never settles

The observer has no verdict on a page that does not settle, and a busy machine may be why. The
journey is then played again from the same start. `page-never-settles` is found only if all of
this holds both times, after the same steps:

- The installation answers and has no open work, while the page still does not settle.
- The page is seen to do something that does not end. Either one and the same request of it has
  had no answer for 10 s, and is not a file being sent. Or it asks at least 120 times in one
  check for the same thing, or for a few things in turn, which is three times what the fastest
  timer of the product can do. The failure names what it asks for, and it must be the same.

Time alone is never the reason. A slow machine makes fewer requests, not more, and it leaves
the installation busy or late with its own answers, which gives no verdict as before.

## Stopping a run

SIGINT, SIGTERM and SIGHUP, which a closed terminal sends, end a run with exit code 2. It ends
its processes and removes its installations first, and further signals do not cut that short.
SIGKILL leaves everything. Each command names what killed runs left in its `--out` directory or
still running anywhere, and removes nothing. It names an installation only if the process that
made it is over. To remove one, from `frontend/`:

```bash
pnpm harness clean DIR/installation-XXXXXX/one   # each directory in it: one, two, new-N
rm -r DIR/installation-XXXXXX
```

A killed Chromium ends by itself and leaves `playwright*` directories in `TMPDIR`.

## What it tries first

[guide.ts](guide.ts) changes the weights of the offers during a run, for every generator. What
was tried already from the same start counts little. A step that only opens a page counts for
what is left to try there, and for whether a step has changed that page since the user saw it.

## Generators

| Name         | Chooses by                                                         | Shortens a failure | Honours `--seed` |
| ------------ | ------------------------------------------------------------------ | ------------------ | ---------------- |
| `seeded`     | A weighted draw among the offers.                                  | With `--reduce`    | Yes              |
| `fast-check` | Model-based commands, one for each act.                            | Yes                | Yes              |
| `bombadil`   | The weighted tree of offers, through Bombadil's `external` driver. | With `--reduce`    | No               |

The last two are candidates and not dependencies of the repository. Their adapters and
binaries are read from `EXPLORER_TOOLS`, which defaults to the ignored
`reports/explorer-tools`. A replay repeats the concrete steps, so it needs neither the
generator nor its seed.

## Steps

Each part of the product is a domain that owns its acts: what a step holds, when it is offered,
how a browser performs it, what it asks of the product and how it ends. [act.ts](act.ts) says
what a domain and an act are. [library](library/domain.ts) is the Library, the page of a Model
and Trash. [documents](documents/domain.ts) are those of a collection or of a Model,
[sets](sets/domain.ts) are the multipart sets, and [people](people/domain.ts) is who is at the
browser and what each person may do.
[printing](printing/README.md) is printers, their queue and prints. [browsing.ts](browsing.ts) has the acts about the browser itself, such as another tab.
To add a domain, write it in a folder of its own and name its steps, its pages and itself in
[domains.ts](domains.ts), and take what it covers out of [elsewhere.ts](elsewhere.ts). It fills its
own part of each start state, so no file of another domain changes for that.

A new start state is for all of them, because a journey about one part needs things of another,
such as a Model to print. It is named in `StartState` ([act.ts](act.ts)), `STARTS`
([colleague.ts](colleague.ts)) and `ROUND` ([command.ts](command.ts)), and each domain says what it
holds then, as [library/stock.ts](library/stock.ts) does. The types ask for that.

### What a user can do, and what is tried

[library/inventory.ts](library/inventory.ts) names every function of `src/lib/api` that changes the
Library, and says which acts do it or why none does. [elsewhere.ts](elsewhere.ts) names those of the
other parts, and what sends a change from outside `src/lib/api`.
`tests/repo/explorer-inventory.test.ts` reads all of `src` by its syntax ([writes.ts](writes.ts)).
It fails when something sends a change and is not named, when what is named has gone, or when an act
that changes the Library is in no entry. Whoever adds such a function therefore decides whether the
explorer does it. The table also lists what is not one call, such as acting on several things at
once or taking something back, and what no page does but the public API allows, such as taking a
document out of Trash.

An act on several things is one intent with a part for each, and all of them must be saved. After a
lost answer any of the parts may have been. Undo is offered for a few seconds only, so the acts
`undo-move`, `undo-tag` and `undo-delete` do something and take it back in one step. The product
takes back a tag or a deletion Model by Model, so each of them is a part.

[offers.ts](offers.ts) puts the offers of all domains together. [user.ts](user.ts) is the person
at the browser, who puts away what the last step left open and meets the trouble around a step:

| Trouble        | What happens                                                              |
| -------------- | ------------------------------------------------------------------------- |
| `slow`         | The answer comes late.                                                    |
| `double`       | The button is pressed twice.                                              |
| `answer-lost`  | The server applies the change and the user never hears of it.             |
| `request-lost` | The change never reaches the server.                                      |
| `refused`      | The server answers with an error and changes nothing.                     |
| `overtaken`    | A colleague changes the same thing between opening an edit and saving it. |
| `barred`       | A colleague takes away the right to save between those two.               |

A change may be refused if somebody overtook it, or if the answer to an earlier change of the
same Model or collection was lost. Then the user must be told. Nothing between the change and
its refusal is accepted, and every other change must be saved.

When the right to save is withdrawn, the button may go away or be disabled. A button that is there,
enabled and does not answer is reported like in any other step.

Nothing goes wrong around an act that happens away from the page, such as a printer that finishes.

[colleague.ts](colleague.ts) is a second user, an administrator who works through the public API.
An open page need not know what they did. The page loaded again must, and the user goes on from
there. Only a right that is withdrawn must stop at once, so then the page is not loaded again.

### Who is at the browser

The administrator begins. With `come-in` they log out and somebody else logs in, in the same tab:
`robin`, who may edit `tools` and look at `spares` when a stocked journey begins, or `kim`, who may
do nothing until somebody lets them. The administrator grants and withdraws rights in the settings,
and the colleague does so while a page is open.

Each act says which role it needs, and where ([rights.ts](library/rights.ts) for the Library). A
person is offered only what they may do. What they may not do has no button, so `overstep` asks the
public API for it as that person: to rename, delete, make or move something where they may not, or to
let somebody in. It must be answered 403 or 404 and change nothing. It is offered more often while
such a person is at the browser.

### What a multipart set prevents

The product keeps a collection while a multipart set is in it, even if that set is in Trash. Such a
collection is not offered for deletion. A part that is added gets a name of its own, because the
one that the page proposes may be taken, and is refused then.

## Reduce a failure

`--reduce` gives back the shortest journey that still ends in the same failure, confirms it and
keeps it in the [corpus](corpus). It needs nothing else from a person. The budget begins once
the installation is up. [reduce.ts](reduce.ts) decides what to try:

1. It repeats the original three times. If one of them does not fail, it says `unstable k/3` and
   does not reduce. A failure before the first step says nothing about the steps, so that attempt
   is made again.
2. It tries to do only what was done to one thing, by the shortest way ([direct.ts](direct.ts)).
   Then it leaves out groups of steps, single steps, troubles, files, the second tab and pairs
   of steps, until a whole round finds nothing. Each attempt begins after a reset.
3. It repeats the result three times, each in an installation that never existed before. Each
   time the same steps must end in the same failure. If they do not, it goes back to the last
   longer journey and reduces that one again.

A step that lost what it needs is left out, not forced. Steps of the colleague are kept or left
out like those of the user. A thing whose rename was removed keeps its old name in the steps
that follow ([shorter.ts](shorter.ts)). Each removal is tried once, so the result is the
shortest that was found and not a proof that no other is shorter.

Two discrepancies are the same failure if the rule of the observer, what it is about and what
the user would notice are the same ([same.ts](same.ts)). Identities and amounts do not count,
but the status of an answer, an exit code, a signal and the number of an error do. A name is compared by its part
in the journey: named by the last step, an old name, changed before, or none of these. A step
that could not be done (`step-impossible`) must also be about a thing that came from the same
place, with its control missing in both or there in both. The observer writes lists as text, so
a name with a comma is only read as one if a step has it. Keep such names out of the start state.

A journey that fails in another way is not accepted. It is saved as `other-N.json`, which can be
replayed or reduced too. A journey ends at the first failure, so one of those may also be why the
original is called unstable.

| Exit code | Meaning                                                                                                |
| --------- | ------------------------------------------------------------------------------------------------------ |
| 0         | Reduced, shown 3 of 3 times in new installations and kept.                                             |
| 1         | Unstable, and nothing was kept. Or a case that is marked as fixed is back.                             |
| 2         | No verdict: the original could not be judged or repeated in time, or a new installation did not start. |

`reduction.json` holds the attempts, the time and the result. When the time runs out before
everything was tried, the result is confirmed and kept all the same, and the message says so.
Confirming is never cut short, so a journey that could not be shortened may exceed the budget.

## Corpus

Each file of [corpus](corpus) is one confirmed case: where it was found, the journey that found
it, the shortest one, what it ended in, and its class and priority. Both are guessed from the
rule that was broken, so correct them by hand if they are wrong. Run `pnpm format` before you
commit a new case.

- An `open` case must go on failing in the same way, and in no other. It is only said to be gone
  when it did not fail in three attempts.
- A `fixed` case must not fail at all, and is tried once. Change the status in the pull request
  that fixes the defect, and leave the file as a regression.

Paths, addresses, credentials and emails are replaced before the journey is repeated, so what was
confirmed is what is kept.

Exploring goes on after an open case. It recognises one by the failure that the case was kept for,
with the [rule above](#reduce-a-failure), and only if what led to it in the shortest journey
happened here too, in the same order: the changes before its last step, and what went wrong around
any of them, such as a lost answer. What the case was kept with is only accepted beside that
failure. Amounts count here: one more part, copy or changed quantity than the case has is a new
failure. The page is then loaded again. If the case is still there, the journey ends and the next
one begins. A replay, a reduction and `--corpus` do not go on after open cases.

`--corpus` repeats all of them without the generator or its seed. It exits with 0 if every case
is as its status says, 1 if one is not, and 2 if one could not be judged, for example because a
step is no longer possible. If a known finding would hide an open case, it is not applied to it.
CI checks the rules of the reducer and the shape of the files. Repeating the cases needs a
browser and is done by hand.

## Known findings

[known-findings.json](known-findings.json) lists defects of the product that are written down
already. An entry covers a discrepancy only if the kind, the subject and a recent step match
and the difference is in that step's own words. In a list nothing else may differ, and a step
that never took effect may only explain what the list shows too much, not what it lacks. Outside
lists, `found` is a pattern for the whole observed text, not for a part of it. The journey
then loads the page again and judges it again. If the step itself was impossible, it is tried
once more there. An entry whose `after` is null is about what changes without a step, such as
what a printer does. Its `subject` and `found` alone tell it, and the check does not wait for it
to pass. Remove an entry when its defect is fixed.

## What it does not do

- Use anything outside the Library, its documents and multipart sets, Trash, the rights of people,
  printers and their queue.
- Give anybody but the administrator the right to use a printer. The printers go on while somebody
  else is at the browser, who sees nothing of them.
- What the [table](#what-a-user-can-do-and-what-is-tried) calls `left`, such as archives and
  share links.
- Choose Models as the cover of a collection, or a picture of the source as the cover of a Model.
- Build a multipart set from a selection in the Library, attach a guide to one, or rename a part.
- Take documents out of Trash in the browser, because no page lists them.
- Upload bytes that a Model holds which the person may not see. What the product should say then
  is open.
- Open a saved view, or drag something to a folder.
- Judge the page of a search or a filter beyond Models that do not exist.
- End a session while two tabs are open.
- Look at the pages of the colleague.
- Expect an open page to follow what a colleague does, except for a right that is withdrawn.
