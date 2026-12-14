import { formatNumber } from "@/lib/format";
import { ENERGY_UNIT } from "@/lib/electricity";
import type { TariffBand, TariffRevision } from "@/lib/api/energy-tariffs";
import { minuteLabel } from "./draft";
import { effectiveDate, tariffText as t, weekdays } from "./text";

export function RevisionCaption({
  revision,
  locale,
}: {
  revision: TariffRevision;
  locale: string;
}) {
  const date = effectiveDate(revision.effective_at, locale);
  return (
    <div className="min-w-0 space-y-0.5">
      <p className="wrap-anywhere text-sm font-medium">
        {t("revision", { version: revision.version })}
        {" · "}
        {revision.kind === "calendar" ? `${revision.currency} · ${revision.zone}` : t("disabled")}
      </p>
      {date && (
        <p className="text-sm text-muted-foreground">
          <time dateTime={revision.effective_at}>{t("effective", { date })}</time>
        </p>
      )}
    </div>
  );
}

/** A stored rate keeps six decimals; show only the digits it actually has. */
function rate(value: string) {
  return formatNumber(Number(value), { maximumFractionDigits: 6 });
}

function PeriodList({ bands }: { bands: TariffBand[] }) {
  return (
    <ul className="space-y-1 text-sm tabular-nums">
      {bands
        .toSorted((a, b) => a.start_minute - b.start_minute)
        .map((band) => (
          <li key={band.start_minute} className="flex flex-wrap justify-between gap-x-3">
            <span>
              {minuteLabel(band.start_minute)}–{minuteLabel(band.end_minute)}
            </span>
            <span>
              {rate(band.rate_per_kwh)} / {ENERGY_UNIT}
            </span>
          </li>
        ))}
    </ul>
  );
}

function DayDetails({ label, bands }: { label: string; bands: TariffBand[] }) {
  return (
    <li className="grid gap-x-4 gap-y-1 py-2 sm:grid-cols-[8rem_minmax(0,1fr)]">
      <span className="text-sm font-medium">{label}</span>
      <PeriodList bands={bands} />
    </li>
  );
}

export function RevisionDetails({ revision }: { revision: TariffRevision }) {
  if (revision.kind === "disabled") return null;
  return (
    <div className="space-y-4">
      <ul className="divide-y divide-border">
        {weekdays.map((day, index) => (
          <DayDetails key={day} label={t(day)} bands={revision.weekdays[index]} />
        ))}
      </ul>
      {revision.exceptions.length > 0 && (
        <section className="space-y-1">
          <h3 className="text-sm font-medium">{t("exceptions")}</h3>
          <ul className="divide-y divide-border">
            {revision.exceptions
              .toSorted((a, b) => a.day.localeCompare(b.day))
              .map((exception) => (
                <DayDetails key={exception.day} label={exception.day} bands={exception.bands} />
              ))}
          </ul>
        </section>
      )}
    </div>
  );
}
