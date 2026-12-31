# Preserve meaning when formatting Library values

The UI needs the difference between an absent measurement and a measured zero. The [domain formatters](../../frontend/packages/domain/src/format.ts) use an em dash for missing measurements. The [backup summary](../../frontend/src/components/settings/settings-format.ts) uses three dots for a missing size and rounds larger values more aggressively. Keep both contracts covered by [domain examples](../../frontend/packages/domain/src/__tests__/format.test.ts) and [Settings examples](../../frontend/src/components/__tests__/settings-panel.test.tsx).

Reuse Intl formatters across cards to avoid repeated construction. Key number formats by locale and options and keep date formatters for the current locale. Compute elapsed time on each call so relative labels remain current. At a week the card shows a calendar date. Invalid dates use the Date display path because the cached Intl formatter throws for them.

[Origin keys](../../frontend/packages/domain/src/provenance.ts) retain their semantic value so callers can translate them. An unfinished import has a null completion value. Reporting it as partial would imply that work had already ended.
