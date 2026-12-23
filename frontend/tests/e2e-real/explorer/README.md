# Explorer

Lets a generator use the Library as a person would, in a real browser and a real
installation, while the [observer](../observer/README.md) judges every step.

```bash
node scripts/explore.ts --generator seeded --seed 7 --budget 10m --out DIR
node scripts/explore.ts --replay DIR/result.json --out OTHER_DIR
```

`--replay` says whether the stored discrepancy was found again, was not found, or another one
was. With `--shorten` it plays the sequence again and again with fewer steps and reports the
shortest that ends in the same discrepancy, until `--budget` is spent. A line for each journey
goes to the error output.

The journey offers the steps that are possible now, with a weight for each, and the generator
only picks one. All generators therefore share the actions, the observer and a reset of the
installation before each journey. `--journeys` and `--length` (8 steps) limit a run. The budget
begins once the first installation is up. While the user works in one installation, another is
made ready.

Journeys begin in turn from each of these, and twice as often from `lived-in`, or from one of
them with `--start`:

| Start      | What the Library holds                                                                    |
| ---------- | ----------------------------------------------------------------------------------------- |
| `lived-in` | A nested collection, a Model with two files, a description and tags, and things in Trash. |
| `stocked`  | Three Models and two collections.                                                         |
| `empty`    | Nothing.                                                                                  |

| Exit code | Meaning                                                                               |
| --------- | ------------------------------------------------------------------------------------- |
| 0         | Nothing found in N actions. It is not a proof that nothing is wrong.                  |
| 1         | A discrepancy that is not a known finding.                                            |
| 2         | No verdict: a journey had none twice, somebody stopped the run or no page was judged. |

`result.json` holds the commit, whether the checkout had changes, the seed, the generator's
version, the start state, the shortest sequence with what was expected and observed, the time
to the first discrepancy and the speed. `checks` says how many checks judged a fact on the
page and how many judged none. `trialsUsed` says how many combinations of start, act and trouble
were tried, and `looks` how many actions changed nothing.

## What it tries first

[guide.ts](guide.ts) changes the weights of the offers during a run, for every generator. What
was tried already from the same start counts little. A step that only opens a page counts for
what is left to try there, and for whether a step has changed that page since the user saw it.

## Generators

| Name         | Chooses by                                                         | Shortens a failure | Honours `--seed` |
| ------------ | ------------------------------------------------------------------ | ------------------ | ---------------- |
| `seeded`     | A weighted draw among the offers.                                  | With `--shorten`   | Yes              |
| `fast-check` | Model-based commands, one for each act.                            | Yes                | Yes              |
| `bombadil`   | The weighted tree of offers, through Bombadil's `external` driver. | No                 | No               |

The last two are candidates and not dependencies of the repository. Their adapters and
binaries are read from `EXPLORER_TOOLS`, which defaults to the ignored
`reports/explorer-tools`. A replay repeats the concrete steps, so it needs neither the
generator nor its seed.

## Steps

[offers.ts](offers.ts) holds the acts, their weights and when each is possible.
[user.ts](user.ts) performs them. A step may carry a trouble:

| Trouble        | What happens                                                              |
| -------------- | ------------------------------------------------------------------------- |
| `slow`         | The answer comes late.                                                    |
| `double`       | The button is pressed twice.                                              |
| `answer-lost`  | The server applies the change and the user never hears of it.             |
| `request-lost` | The change never reaches the server.                                      |
| `refused`      | The server answers with an error and changes nothing.                     |
| `overtaken`    | A colleague changes the same Model between opening an edit and saving it. |

A change may be refused if somebody overtook it, or if the answer to an earlier change of the
same Model or collection was lost. Then the user must be told. Nothing between the change and
its refusal is accepted, and every other change must be saved.

[colleague.ts](colleague.ts) is a second user, an administrator who works through the public API.
An open page need not know what they did. The page loaded again must, and the user goes on from
there.

## Known findings

[known-findings.json](known-findings.json) lists defects of the product that are written down
already. An entry covers a discrepancy only if the kind, the subject and a recent step match
and the difference is in that step's own words. In a list nothing else may differ. The journey
then loads the page again and judges it again. If the step itself was impossible, it is tried
once more there. Remove an entry when its defect is fixed.

## What it does not do

- Print, add a Revision or use anything outside the Library, a Model and Trash.
- Judge the page of a search or a filter beyond Models that do not exist.
- End a session while two tabs are open.
- Look at the pages of the colleague, or give them fewer rights than an administrator.
- Expect an open page to follow what a colleague does.
