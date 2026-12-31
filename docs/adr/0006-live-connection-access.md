# Confirm the access of open WebSockets from the database

A WebSocket is authorized when it opens and can stay open for days. Signing out, deactivating an account or removing a grant takes effect on the next HTTP request, so an open socket needs an equivalent of that next request. [SocketAccess](../../backend/app/api/live_access.py) supplies it for the events stream and the printer status stream.

## Read the database instead of announcing revocations

Several processes can serve one database. A registry of open sockets only knows about its own process, and event delivery is best effort, so neither can prove that a revocation reached every socket. Each connection therefore repeats its authorization from committed state. The login generation (`auth_version`) already ends every HTTP session of an account, and the ticket carries the generation that requested it. A socket opened by a newer login keeps working when an older one is revoked.

## Bound the age of an answer

A connection asks again every two seconds. A frame waits for a new answer when the last confirmed one is five seconds old, so no frame starts more than five seconds after a revocation commits, even if the periodic check is late. The age counts from before the query starts. Querying for every frame would put a database read on the telemetry path. Two seconds leaves room for a slow check before frames begin to wait.

The check for a printer socket takes two statements and the one for an events socket at most three, however many channels it follows. It resolves followed Models upward from their Collections, so its cost depends on the page the user is viewing and not on the size of the Library.

## Close on any lost access

One lost channel closes the whole connection. A frame already handed to a socket does not say which channel it came from, so dropping only the channel could let one more notice through. The client reconnects, follows what it may still see, and refetches after `resync`. An ended session fails the next ticket request with 401 and signs the tab out. A removed grant fails with 403 for a printer, or is refused as a subscription for a Model, and leaves the user signed in.

An unanswered check also closes the connection, with code 1011 instead of 1008. A database that is being restored cannot vouch for anyone.

## Say that a quiet connection is alive

A dead link closes nothing at the browser, and a page that goes on showing its last frame offers controls for a state that may be long gone. A printer can be quiet for hours, so silence alone proves nothing. The printer socket therefore sends `alive` every five seconds, and the page takes fifteen seconds of silence for a lost connection. The events socket carries no state to act on and has polling as its recovery, so it sends none.

[Connection tests](../../backend/tests/integration/api/test_live_access.py) cover each revocation and its timing. A [process test](../../backend/tests/e2e/test_live_access.py) commits the revocation outside the process that holds the socket.
