# Printing

The domain of the explorer about printers, their queue, what they print and its history.

```bash
node scripts/explore.ts --generator seeded --seed 7 --budget 10m --domain printing --out DIR
```

`--domain printing` keeps to these acts and to the steps of the Library that lead to a file.
`--domain all` mixes them with everything that changes the Library, so a Model may be deleted
while it prints. The default is `library`, which has no printers.

| Start      | What it holds                                                                                                                                     |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workshop` | The Library of `stocked`, and two printers that do nothing.                                                                                       |
| `busy`     | The same, with a print on the Voron and another behind it. A print on the Prusa has ended and waits for its operator, with another behind it too. |

[inventory.ts](inventory.ts) says for every write of the web application which act does it, or
why there is none. `tests/repo/explorer-inventory.test.ts` fails when one is missing.

## The printers

They are always the emulator's. [bench.ts](../../harness/bench.ts) stands at the machines, apart
from PrintStash. It works their screens and owns the line between each printer and PrintStash,
which can be slow, cut, or `mute`: then the printer begins the next print and its answer is lost.

A print would last an hour by the emulator's clock. It ends when the act `printer-finishes`,
`printer-fails` or `printer-cancels` ends it, so no journey waits for one.

## What is expected

[workshop.ts](../../observer/workshop.ts) holds what should be true and
[workshop-judge.ts](../../observer/workshop-judge.ts) compares it after every step with

- what each emulator received, order by order and with the bytes of the file at that moment,
- what the emulator does and its own history,
- the public API, and
- the page that is open, and the page loaded again.

The queue starts prints in its own time. A print whose turn it is may therefore wait or have
begun, and must have begun after 50 s. `await-printer` waits for that. Until then the explorer
does nothing to that print or its printer, because the outcome would depend on who is first. A
journey ends once each printer has begun what it owes. If the time of the run is over first,
`unjudged` in `result.json` names those starts. While it waits, the observer reads only the printers.
PrintStash also has 50 s to notice that a printer is gone or back. What a printer did meanwhile
may be unknown until it is back.

The limit is 50 s because PrintStash looks at a queue that nothing woke every 30 s.

A printer that prints, or is paused in a print, must not begin another one, and PrintStash must not
ask it to. A start then sends nothing and leaves no print in the history. The pages do not offer it
and say why. `send-print` and `start-file` look for that reason, then ask the API for the start all
the same, which must be refused with `printer_busy` ([withheld.ts](withheld.ts)). If PrintStash lists no print
there, the page is old, and its user loads it again. If the printer itself answers that it is busy
with the same file, nobody knows whose start that was, and the print is `unknown`. A print in the queue
waits. A print that is replaced by another start is always reported. A printer also keeps the file
that it prints: nobody can write or delete that one meanwhile.

A print that is tried again keeps its place, so it may go before the one whose turn it was, or after.

A print that the printer began has one run in its history, and no other print has the same. PrintStash
keeps the whole time of a print that it watched and the time of printing of one that it only read
about, so either is accepted. When the journey ends, the filament of each print of a Model in the
Library is compared with that run too.

## What it does not do

- Print from a Model with more than one G-code file. Such a Model is left out: nothing sends or
  queues it.
- Say that a print whose start got no answer did not print. Only `Printed` is pressed.
- Change or delete a printer, plan its maintenance, import its history, or stop it in an emergency.
  These are left for later by choice.
- Let a colleague change the same print between opening an edit and saving it.
- Send again after a lost answer. Nobody can know whether the first one arrived, and sending
  twice is two orders.
- Resolve a print that PrintStash lost sight of. `resolve-print` only checks that a print that
  still runs cannot be closed.
- Look at temperatures, materials, cameras, costs or maintenance.
- Use printers of another kind than Moonraker.
