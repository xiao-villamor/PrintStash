# Lifecycles

Each diagram shows the states of one kind of record and what moves it between
them. PrintStash refuses to move a record along a step that its diagram lacks,
and a query that moves several at once names the states it starts from. The
diagrams come from the code: after changing a lifecycle, run
`uv run python -m scripts.lifecycles` in `backend/`.

## Print Job

```mermaid
stateDiagram-v2
    state "On the printer" as on_the_printer {
        paused
        printing
        started
    }
    [*] --> queued: queued
    [*] --> uploading: sent directly
    [*] --> started: found on the printer
    [*] --> completed: recorded afterwards
    [*] --> cancelled: recorded afterwards
    [*] --> failed: recorded afterwards
    queued --> uploading: claimed for a printer
    queued --> cancelled: removed from the queue
    uploading --> queued: start refused or held
    uploading --> started: start confirmed
    uploading --> completed: sent without a start, finished
    failed --> printing: reported printing
    paused --> printing: reported printing
    started --> printing: reported printing
    uploading --> printing: reported printing
    failed --> paused: reported paused
    printing --> paused: reported paused
    started --> paused: reported paused
    uploading --> paused: reported paused
    paused --> started: report was another print
    printing --> started: report was another print
    on_the_printer --> completed: finished
    on_the_printer --> cancelled: cancelled
    uploading --> cancelled: cancelled
    on_the_printer --> failed: failed or no answer
    uploading --> failed: failed or no answer
    failed --> queued: retried
    failed --> started: found printing
    failed --> completed: found finished
    failed --> cancelled: found cancelled
    cancelled --> [*]
    completed --> [*]
```

## Pending Import

```mermaid
stateDiagram-v2
    [*] --> captured: captured
    [*] --> resolving: file received
    captured --> resolving: resolution starts
    failed --> resolving: resolution starts
    resolving --> captured: resolution interrupted, repaired by an audit
    captured --> review: contents known
    resolving --> review: contents known, repaired by an audit
    review --> importing: import accepted
    importing --> completed: imported
    captured --> failed: failed or expired
    importing --> failed: failed or expired
    resolving --> failed: failed or expired
    review --> failed: failed or expired
    completed --> review: retried with its contents
    failed --> review: retried with its contents
    completed --> captured: retried from the start
    failed --> captured: retried from the start
    importing --> review: repaired by an audit
    importing --> captured: repaired by an audit
    captured --> dismissed: dismissed
    completed --> dismissed: dismissed
    failed --> dismissed: dismissed
    review --> dismissed: dismissed
    dismissed --> [*]
```

## Artifact upload

```mermaid
stateDiagram-v2
    state "Transfer" as transfer {
        created
        uploading
        verifying
    }
    [*] --> created: requested
    created --> uploading: first part
    uploading --> verifying: all parts sent
    verifying --> ingesting: contents verified
    ingesting --> completed: ingested
    transfer --> failed: failed
    ingesting --> failed: failed
    failed --> uploading: resumed
    transfer --> aborted: cancelled
    failed --> aborted: cancelled
    transfer --> expired: expired
    failed --> expired: expired
    aborted --> [*]
    completed --> [*]
    expired --> [*]
```
