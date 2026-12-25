# Move Statistics plots between ranges

Changing the time range or the step used to replace a Statistics chart with a placeholder and then with an unrelated drawing. The reader had to find the same day again. The [plot](../../frontend/src/components/statistics/plot.tsx) now keeps one drawing mounted and moves it to the new range.

## Mix the scales, not the paths

Recharts animates the shape of a path. Two ranges have different numbers of points, so a path tween pairs unrelated days. Both axes of a plot are straight lines, so the [frame geometry](../../frontend/src/components/statistics/plot-frame.ts) mixes the scales themselves. Days, ticks and marks use the same mixed scale and stay locked together. Statistics trends, columns, outcomes and sparklines therefore draw their own SVG. Cost reports, energy and telemetry still use Recharts with the shared style.

A tick that both ranges name stays fully drawn. Other ticks leave in the first half and arrive in the second, so two labels never overlap. A new column rises from zero. A new point of a line starts between its neighbours. A gap has no height to leave from, so its replacement appears at the real reading.

A second change starts from the layout on screen. A resize fits the plot at once, and so does reduced motion. The [frame hook](../../frontend/src/components/statistics/use-plot-frame.ts) memoizes the target because naming dates on every frame cost more than drawing them.

## Hold a whole reading

[Held](../../frontend/src/components/statistics/held.tsx) freezes the previous children while the next range loads. Keeping only the previous rows would draw old rows against new dates. Its key names the printer, material, collection or measure, so one subject never shows the facts of another.

## Give every bucket a place

The API returns only the buckets that have records. [Calendar buckets](../../frontend/src/components/statistics/chart-format.ts) fill the rest of the range. A day without prints used no filament and counts as zero. Its success rate and cost are unknown and stay missing. When a range has no filament readings at all, the total stays unknown.

## Play an entrance once

Browsers restart a CSS animation when an element moves in the document, which happens to every row that changes rank. The [entrance hook](../../frontend/src/lib/use-chart-entrance.ts) removes its class when the animation ends. Reduced motion is handled in the stylesheet.

The [geometry tests](../../frontend/src/components/statistics/__tests__/plot-frame.test.ts) and the [browser journey](../../frontend/tests/e2e/statistics-chart-motion.spec.ts) cover these rules.
