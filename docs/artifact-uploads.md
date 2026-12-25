# Resumable Artifact uploads

PrintStash uses one provider-neutral upload session for browser model, G-code,
and revision uploads. The server chooses the transfer mode from the active
storage backend's proven capabilities:

- `native_parts` sends large parts directly from the browser to an
  S3-compatible staging object. The API issues short-lived, operation-scoped
  instructions and records receipts, but does not proxy object bytes.
- `api_chunks` sends fixed-size resumable chunks through PrintStash. It is the
  fallback for local storage, WebDAV, SFTP, and S3-compatible endpoints that do
  not prove the required checksum, listing, signing, and cleanup behavior.
- `simple` uses the same bounded, verified API path as chunk mode but needs one
  request for a file no larger than the canonical chunk size.

Clients should create a session, request its current plan, transfer only the
missing parts, and finalize it. After an interruption, retain only the opaque
PrintStash session ID and request a fresh status and plan. Do not persist signed
URLs or native upload receipts. `DELETE /api/v1/artifact-uploads/{id}` cancels a
session before ingestion. Repeating a successful cancellation returns the
aborted session. If finalization holds the session lock or ingestion has
started, cancellation returns HTTP 409. Read the session again to track the
original operation.

Cancellation disables further transfers before removing staged data. If cleanup
is interrupted, the session can remain in `failed` with retries disabled. Repeat
the cancellation to finish cleanup. Do not try to resume from its part list.

Simple integrations such as slicer hooks follow the returned plan serially:
upload each part in index order with its byte offset, length, and SHA-256, then
call `finalize`. Small files receive a one-part `simple` plan. Clients do not
need browser storage or provider-specific knowledge.

## Interrupted connections

When the connection drops, the browser keeps the upload and tries again until the
server answers or the session expires (`VAULT_STAGING_IMPORT_LEASE_HOURS`, 24 hours
by default). It sends again at most the part that was in flight: up to 8 MiB through
PrintStash, or one provider part with `native_parts`. A bulk upload holds its queue
meanwhile. The page must stay open. **Cancel upload** works without a connection.

Other clients can do the same. Send an `Idempotency-Key` when creating a session and
repeat the request with the same key and body: PrintStash returns the session it
already opened while that session is active. Repeating `finalize` returns the same
Job. After `409 artifact_upload_state_conflict`, read the session and use its
`job_id` if it has one. ZIP archives use a single request and do not resume.

## Limits and recovery

`VAULT_MAX_UPLOAD_MB` limits one file. Staging admission also enforces
`VAULT_STAGING_MAX_PENDING`, `VAULT_STAGING_MAX_ACTIVE_PER_USER`,
`VAULT_STAGING_MAX_GB`, and `VAULT_STAGING_MIN_FREE_GB`. The two count limits
cover only work in flight; a failed import kept for a retry and a Pending Import
awaiting review count only toward the byte budget. The API bounds chunk
bodies and rate-limits session creation, plan refresh, part/chunk recording, and
finalization.

Session state and part receipts are durable. Startup and periodic reconciliation
expire abandoned work, abort only positively owned native operations, and report
uncertain cleanup as a retryable safe failure. Verified staging is retained until
normal Artifact persistence succeeds or an explicitly owned abort removes it.

## S3 bucket CORS

Direct browser uploads require CORS on the bucket itself; PrintStash does not
modify bucket policy or CORS configuration. Add every exact browser origin that
serves the PrintStash frontend. Do not use `*` for an authenticated deployment.

An AWS-style bucket rule is:

```json
[
  {
    "AllowedOrigins": ["https://printstash.example.com"],
    "AllowedMethods": ["PUT"],
    "AllowedHeaders": ["content-type", "x-amz-checksum-sha256"],
    "ExposeHeaders": ["ETag", "x-amz-checksum-sha256"],
    "MaxAgeSeconds": 300
  }
]
```

Configure `VAULT_CORS_ORIGINS` with the same exact frontend origins so browser
requests to the PrintStash API are also restricted correctly. If the endpoint
cannot prove native multipart checksum or cleanup semantics, PrintStash safely
uses `api_chunks`; missing bucket CORS will otherwise appear as a browser
transfer failure even when server-side S3 access succeeds.

## Operator checks

Confirm that an interrupted upload reports its received parts after an API
restart, finalizes to the expected Model, and leaves no incomplete multipart
operation after cancellation or expiry. For S3-compatible services, repeat this
against each advertised target because checksum and CORS support vary between
implementations.
