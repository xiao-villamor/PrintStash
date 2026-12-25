# Let an upload outlive a lost connection

A home upload runs over Wi-Fi or a phone link, and the connection can drop for seconds in the middle of a large file. [The upload client](../../frontend/src/lib/artifact-upload.ts) treats that as a pause. The [waiting rules](../../frontend/src/lib/upload-retry.ts) live apart from the transfer so that every request follows the same ones.

## Separate silence from a refusal

A request that PrintStash never answered can be repeated. That covers a failed `fetch` and a 502, 503 or 504 page written by a proxy, which people see while the server restarts. An answer with a PrintStash error code is final, also when its status is 503. Two refusals remain a "not yet", as before: a full staging area and an exhausted request budget.

A server fault (500) stays final. Repeating it would hide defects behind a long wait.

## Ask the server what it has

The browser cannot know whether a lost request arrived. Creating a session repeats safely because the server returns the active session for the same `Idempotency-Key`. Finalizing repeats safely because a session has at most one Job. Before sending a part again the client reads a fresh plan, so it sends at most the one part that was in flight.

A state conflict says that another request moved the session: the lost one, or a second tab uploading the same file. The client reads the session and adopts its Job when there is one. Parts have a unique constraint, so the slower of two tabs gets that conflict too.

## Bound the wait by what the server keeps

Waits grow from one second to thirty, and the browser's `online` event ends the current one. An upload stops waiting when its session would have expired. The client measures that lifetime from the server's own two timestamps, because a browser clock can be days off. A part that is lost six times in a row while the server answers other requests fails, because the obstacle is then on the path of the part, such as a bucket without CORS.

Waiting for the import Job has its own limit of fifteen minutes. It does not run out while the server is unreachable.

## Hold the queue at the waiting file

A bulk queue sends one file at a time, so a file that waits holds the rest. Its successors would only fail for the same reason.

## Cancel without the server

Cancelling stops the transfer at once and tells the server when it can. If the lost request had already started the import, the import continues and the task follows it. The server refuses to discard a session whose Job owns the bytes.

Cancelling while the answer to the create request is still missing can leave an empty session on the server. It holds an upload slot until it expires, or until the same file is uploaded again.

## Not covered

ZIP archives are sent in one request and still start over. [Known limitations](../known-limitations.md) names this.
