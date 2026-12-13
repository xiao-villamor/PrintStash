import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { CartesianGrid, ResponsiveContainer, Scatter, ScatterChart, XAxis, YAxis } from "recharts";
import type { MeterPoint, Quantity } from "@/lib/api/energy";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { energyDate, readingValue } from "./presentation";

export function MeterHistory({
  points,
  truncated,
  hours,
  end,
}: {
  points: MeterPoint[];
  truncated: boolean;
  hours: number;
  end: number;
}) {
  const { t, locale } = useI18n();
  const tableId = useId();
  const [tableOpen, setTableOpen] = useState(false);
  if (points.length === 0)
    return <p className="text-sm text-muted-foreground">{t("energy.noSample")}</p>;

  return (
    <div className="space-y-3">
      <div className="grid gap-3 lg:grid-cols-2">
        <MeterSeries quantity="power" points={points} hours={hours} end={end} />
        <MeterSeries quantity="energy" points={points} hours={hours} end={end} />
      </div>
      <p className="text-xs text-muted-foreground">
        {t("energy.gaps")}
        {truncated && ` ${t("energy.truncated")}`}
      </p>
      <div className="rounded-lg border border-border p-2 text-sm">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={tableOpen}
          aria-controls={tableId}
          onClick={() => setTableOpen((open) => !open)}
        >
          {t("energy.readingTable")}
        </Button>
        <div id={tableId} hidden={!tableOpen} className="mt-2 max-h-72 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="text-muted-foreground">
                <th scope="col" className="p-2">
                  {t("energy.time")}
                </th>
                <th scope="col" className="p-2">
                  {t("energy.reading")}
                </th>
                <th scope="col" className="p-2">
                  {t("energy.segment")}
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {points
                .slice()
                .reverse()
                .map((point) => (
                  <tr
                    key={`${point.binding_id}:${point.epoch}:${point.quantity}:${point.observed_at}`}
                  >
                    <td className="p-2">
                      {energyDate(point.observed_at, locale)}
                      {!point.verified_time && ` · ${t("energy.unverifiedTime")}`}
                    </td>
                    <td className="p-2 tabular-nums">
                      {t(`energy.value.${point.quantity}`, {
                        value: readingValue(point.quantity, point.value),
                      })}
                    </td>
                    <td className="p-2 tabular-nums">
                      {t("energy.segmentValue", { binding: point.binding_id, epoch: point.epoch })}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function MeterSeries({
  quantity,
  points,
  hours,
  end,
}: {
  quantity: Quantity;
  points: MeterPoint[];
  hours: number;
  end: number;
}) {
  const { t, locale } = useI18n();
  const latestBinding = points.at(-1)?.binding_id;
  const series = points.filter(
    (point) => point.quantity === quantity && point.binding_id === latestBinding,
  );
  const latest = series.at(-1);
  const divider = quantity === "power" ? 1000 : 1_000_000;
  const start = end - hours * 3600_000;
  const data = series.flatMap((point) => {
    const time = parseApiInstant(point.observed_at)?.getTime();
    return point.epoch === latest?.epoch && point.verified_time && time !== undefined
      ? [{ time, value: point.value / divider }]
      : [];
  });
  const tickTime = new Intl.DateTimeFormat(
    locale,
    hours > 24 ? { month: "short", day: "numeric" } : { hour: "numeric", minute: "2-digit" },
  );
  return (
    <div className="min-w-0 space-y-1 rounded-lg border border-border p-3">
      <p className="text-sm font-medium">{t(`energy.series.${quantity}`)}</p>
      {latest ? (
        <p className="text-sm tabular-nums">
          <span>
            {t(`energy.value.${quantity}`, { value: readingValue(quantity, latest.value) })}
          </span>
          <span className="ml-2 text-xs text-muted-foreground">
            {latest.verified_time
              ? energyDate(latest.observed_at, locale)
              : t("energy.unverifiedTime")}
          </span>
        </p>
      ) : (
        <p className="text-xs text-muted-foreground">{t("energy.noSample")}</p>
      )}
      {data.length > 0 && (
        <div aria-hidden className="text-xs text-muted-foreground">
          <ResponsiveContainer width="100%" height={128}>
            <ScatterChart accessibilityLayer={false}>
              <CartesianGrid stroke="currentColor" opacity={0.15} vertical={false} />
              <XAxis
                dataKey="time"
                type="number"
                domain={[start, end]}
                allowDataOverflow
                tickFormatter={(value: number) => tickTime.format(value)}
                tick={{ fill: "currentColor" }}
              />
              <YAxis
                dataKey="value"
                type="number"
                domain={["auto", "auto"]}
                tickCount={4}
                tickFormatter={(value: number) => formatNumber(value)}
                tick={{ fill: "currentColor" }}
              />
              <Scatter
                data={data}
                fill="currentColor"
                className="text-primary"
                isAnimationActive={false}
              />
            </ScatterChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
