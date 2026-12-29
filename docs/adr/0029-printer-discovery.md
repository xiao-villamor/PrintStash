# Look for printers without becoming a scanner

PrintStash can find printers on the local network. It runs in homes where every
other device is somebody's, and often in a container that cannot hear the
network. These rules follow from that.

## Only a printer's own answer counts

The [address search](../../backend/packages/printstash-core/src/printstash_core/printers/discovery/probe.py)
has a fixed list of ports and asks only for reads that need no login. A
[signature](../../backend/packages/printstash-core/src/printstash_core/printers/discovery/signatures.py)
either recognises a known printer or yields nothing. The result carries no status
code, body or error of any other device, so neither the API nor the log can tell
what else is on the network. Ranges are private and hold at most 256 addresses.

A connection gets 500 ms. A machine that accepted one gets two seconds to answer,
because small printer boards are slower to speak than to connect.

An announcement counts only for the address it came from. Names and models are
bounded, and text with control or bidirectional characters is dropped.

## Asking an address is always somebody's decision

The hourly search listens. Opening **Add printer** listens too. Asking each address
takes a click, or an administrator who allowed it in the background. Behind a
bridge the first click also confirms the range, because a guess from the browser's
address can be wrong.

## Say when nothing can be heard

A container on a bridge receives no announcement, and an empty list would read as
"no printers". PrintStash compares its interfaces with the ends of virtual cables
to [tell the two apart](../../backend/packages/printstash-core/src/printstash_core/printers/discovery/interfaces.py),
and each detector stores whether it ran and why not.
`VAULT_PRINTER_DISCOVERY_NETWORK` corrects a wrong guess.

## A found printer is a hint

Found printers live in [their own table](../../backend/app/db/models/printer_discovery.py),
apart from the printers in use. A row disappears when the printer is added, after
three searches of the detector that saw it, or after a week. A search of one range
says nothing about a printer that announces itself elsewhere, so it never counts as
a miss for it. A hidden printer is kept for a year, or it would come back each week.

The search is a Job in the network lane. The maintenance lane runs one Job at a
time, and somebody looking at the dialog would wait for a backup.

## Try the connection before saving

The [connection test](../../backend/app/api/v1/printers.py) runs the checks of
**Diagnostics** on a printer that is not stored. A wrong access code is then
corrected in the form. A printer that is switched off can still be added.

## One place finds `.local` names

Printers are reached over HTTP, WebSockets, MQTT and FTPS, by four libraries. All of
them [dial through one module](../../backend/packages/printstash-core/src/printstash_core/printers/dialing.py),
which asks the network for a `.local` name and changes only the address dialled. The
URL keeps the name, so the `Host` header and the certificate check still use it.

An answer must be a private IPv4 address. It is reused for a minute, a missing one for
15 seconds. Without an answer the system resolver decides, so an entry in
`extra_hosts` still works. Moonraker has its own connection pool for this reason:
Spoolman and single sign-on share the other one, and their names are not printers.

## The server keeps OctoPrint's key

OctoPrint's Application Keys plugin gives a key to whoever holds the token of a
request. The [request](../../backend/app/modules/printing/octoprint_keys.py) is a row
for the administrator who made it, bound to one address, with both secrets encrypted.
The browser holds its ID, and the connection test and the save look the key up.
A row lasts five minutes while waiting and as long again once allowed.

PrintStash asks OctoPrint only while a browser waits, so closing the dialog ends the
exchange: OctoPrint drops a request nobody has asked about for five seconds.
