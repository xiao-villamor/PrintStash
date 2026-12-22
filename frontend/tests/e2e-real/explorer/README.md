# Explorer

Lets a generator use the Library as a person would, in a real browser and a real
installation, while the [observer](../observer/README.md) judges every step.

```bash
node scripts/explore.ts --generator seeded --seed 7 --budget 10m --out DIR
node scripts/explore.ts --replay DIR/result.json --out OTHER_DIR
```

`--replay result.json --shorten` plays the sequence again and again with fewer steps and
reports the shortest that ends in the same discrepancy, until `--budget` is spent. A line for
each journey goes to the error output.

The journey offers the steps that are possible now, with a weight for each, and the generator
only picks one. All generators therefore share the actions, the observer and a reset of the
installation before each journey. `--journeys`, `--length` (12 steps) and
`--start empty|stocked` limit or shape a run. The budget begins once the installation is up.

| Exit code | Meaning                                                                               |
| --------- | ------------------------------------------------------------------------------------- |
| 0         | Nothing found in N actions. It is not a proof that nothing is wrong.                  |
| 1         | A discrepancy that is not a known finding.                                            |
| 2         | No verdict: over a fifth of the journeys were inconclusive, or no page could be read. |

`result.json` holds the commit, whether the checkout had changes, the seed, the generator's
version, the start state, the shortest sequence with what was expected and observed, the time
to the first discrepancy and the speed. `checks` says how many checks judged a fact on the
page and how many judged none.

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

| Trouble        | What happens                                                  |
| -------------- | ------------------------------------------------------------- |
| `slow`         | The answer comes late.                                        |
| `double`       | The button is pressed twice.                                  |
| `answer-lost`  | The server applies the change and the user never hears of it. |
| `request-lost` | The change never reaches the server.                          |
| `refused`      | The server answers with an error and changes nothing.         |

After a change made from a page that may be out of date, both the change and its refusal are
accepted, but nothing between them.

## Known findings

[known-findings.json](known-findings.json) lists defects of the product that are written down
already. An entry covers a discrepancy only if the kind, the subject and a recent step match
and the difference is in that step's own words. The journey then loads the page again and
judges it again. Remove an entry when its defect is fixed.

## What it does not do

- Print, add a Revision or use anything outside the Library, a Model and Trash.
- Judge the page of a search or a filter beyond Models that do not exist.
- End a session while two tabs are open.
- Act as another user.
