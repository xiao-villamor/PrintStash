# Let the live connection say when the server is back

A home server restarts, and a phone changes from Wi-Fi to mobile data. Both cut the connection for a few seconds. Before, a page that was loading at that moment stayed blank or on an error until somebody reloaded it.

## One signal once the app runs

[events.ts](../../frontend/src/lib/events.ts) already keeps one connection per tab, reconnects with a backoff and hears `resync` when the server greets it again. `whenServerReturns` lets other code wait for that greeting. A read or a session check that was lost waits there, so nothing polls the server on its behalf.

A proxy that does not pass WebSockets would never deliver a greeting. A granted ticket followed by a socket that never opened counts as an answer too, because PrintStash itself issued the ticket. A connection that still claims to be open when a read is lost is closed and opened again. Browsers can take minutes to notice a dead link.

Tabs wait a random part of each backoff so they do not all reach a starting server together. A hidden tab does not reconnect until it is shown.

## Repeat only what is safe to repeat

A read is repeated when PrintStash never answered: the network failed, or a proxy replied 502, 503 or 504 in its place. A 503 with a PrintStash error code is an answer. So are a 500, a 4xx and a bug in the page, and repeating those would hide them.

[read-recovery.ts](../../frontend/src/lib/read-recovery.ts) repeats only reads that a visible screen still uses, three times each until one succeeds. It repeats the same read, so a lost next page returns as the next page. Writes are never repeated. Nobody knows whether they arrived. Signing out forgets every wait.

## A small script for the time before the app

When the app's own code is lost there is no session, no live connection and no React. [theme-bootstrap.js](../../frontend/public/theme-bootstrap.js) runs first and loads apart from that code, so it handles this case alone. It asks `/api/v1/health` with a backoff, and reloads once the server answers. This is the only probe in the app, and it runs only after code was lost.

A reload cannot fix a file that is really missing or code that throws. The script reloads once when the server was reachable all along, and at most three times in five minutes when it was not. After that it says so and offers **Reload page**. A tab that cannot store the count never reloads by itself. Errors from browser extensions are ignored.

This script can be lost too, and then nothing in the page can retry. The document's own styles cover that: ten seconds later they show the same text and a plain link that reloads the page. Neither needs a script. An inline script could retry by itself, but the Content-Security-Policy would need a hash that changes with every edit.

A screen whose code was lost while moving to it uses the same script. If the reader has moved on to a page that works by the time the server answers, that page stays.

## Text without a language file

The notice cannot depend on a catalog that may be the lost file. Its English text is in [index.html](../../frontend/index.html). `locale-shell.js`, which already translates the shell before React, replaces it with the same catalog messages in the saved language. If that file is lost too, the English text stays. Its style is inline because the stylesheet can be lost as well. The Content-Security-Policy allows inline styles and rejects inline scripts, so the logic stays in the external file.

We considered retrying reads for longer instead. A longer retry has to guess how long an outage lasts, keeps screens on a spinner when the server is really down and sends requests that cannot succeed.
