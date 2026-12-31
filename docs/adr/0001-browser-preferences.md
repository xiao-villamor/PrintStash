# Keep browser preferences outside the domain

The app owns browser storage. The domain validates saved values and decides what they mean. This lets [preference rules](../../frontend/packages/domain/src/index.ts) run without a DOM and lets the app handle access failures without changing those rules.

## Scope and recovery

[Library return links](../../frontend/src/lib/last-collection.ts) use the verified account’s keys. A scoped read never inherits another account’s choice or an older unscoped value. Navigation still works when storage is unavailable. Omit the root and the default Models view from query parameters so equivalent links share a cache key. A malformed UTF-16 path cannot be encoded in a URL, so discard that field independently of the view.

[Card slots](../../frontend/src/lib/card-metrics.ts) and [metadata visibility](../../frontend/src/lib/metadata-preferences.ts) belong to the browser. A failed write leaves the current document’s choice in effect until a successful write or reload. Serialization errors must still surface. Reset all three slots when any stored ID is invalid. Previously saved triples can contain repeated known IDs. Preserve the legacy display order for the original defaults. Only an explicit false hides a known metadata field, so fields added after a preference was saved remain visible.

The [reload tests](../../frontend/tests/e2e-real/customization.spec.ts) exercise persisted settings. The [adapter tests](../../frontend/src/lib/__tests__/metadata-preferences.test.ts) exercise recovery after storage refuses a write.
