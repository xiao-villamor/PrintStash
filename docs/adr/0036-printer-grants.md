# Tie permission to send to the connection that was allowed

PrintStash watches five LAN protocols and sends to them only with permission. That permission used to live in a server variable, which most people who run a printer cannot edit. A superuser can now give it in the printer's settings.

## Store what was allowed, not a switch

A switch on the printer would survive a change of address and authorise a machine nobody looked at. A [grant](../../backend/app/modules/printing/native_dispatch.py) stores a digest of the provider, address, serial number and credential. Every read compares it with the connection in use, so no code has to remember to clear it. Returning to the exact connection makes the grant valid again, because that is what was allowed.

The digest is keyed with the installation's encryption key. A plain hash of a short check code could be guessed from a leaked backup. The key also decides what a restore does: with the original key the grant still holds, and without it the superuser must allow the printer again.

The grant is loaded with the printer. The queue checks many printers for many jobs and must not make a query for each pair.

## Ask the printer before saving

Giving a grant contacts the printer. Creality and Flashforge report their model, and one outside the [registry](../../backend/packages/printstash-core/src/printstash_core/printers/evidence.py) is refused. Duet and Raise3D do not report it, so the screen names the supported models and the person decides.

A grant can be withdrawn while a file uploads. The start command therefore checks it once more. That refusal proves that nothing started, so the job fails plainly instead of asking someone to look at the printer.

## Keep the server variable as a second route

Existing installations depend on it, and UltiMaker keeps its pairing there. It is not an upper limit: either route is enough. The settings name the one in effect, so nobody turns off a switch and believes that the printer is safe.

## Say what has been tried in one place

The registry gives each machine and action a level: emulator, user report or real printer. The settings and the table in the [provider guide](../provider-support.md#what-has-been-tried) both come from it. A test compares the table and requires a validation log entry before anything can claim a real printer. Sending does not wait for that proof. It is off by default and the confirmation says what is missing.
