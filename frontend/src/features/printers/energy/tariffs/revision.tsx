import { uiText } from "@/lib/locale";
import { Disclosure } from "../../disclosure";
import { useState } from "react";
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

function PeriodList({ bands }: { bands: TariffBand[] }) {
  return (
    <ul className="space-y-1 px-2 pb-2 text-sm tabular-nums">
      {bands
        .toSorted((a, b) => a.start_minute - b.start_minute)
        .map((band) => (
          <li key={band.start_minute} className="flex flex-wrap justify-between gap-x-3">
            <span>
              {minuteLabel(band.start_minute)}–{minuteLabel(band.end_minute)}
            </span>
            <span>
              {band.rate_per_kwh} / {uiText("costs.kwh")}
            </span>
          </li>
        ))}
    </ul>
  );
}

function DayDetails({ label, bands }: { label: string; bands: TariffBand[] }) {
  const [expanded, setExpanded] = useState(false);
  return (
    <Disclosure
      className="rounded-md border border-border"
      onOpenChange={(next) => setExpanded(next)}
      triggerClassName="cursor-action p-2 text-sm font-medium"
      label={<> {label} </>}
    >
      {expanded && <PeriodList bands={bands} />}
    </Disclosure>
  );
}

export function RevisionDetails({ revision }: { revision: TariffRevision }) {
  if (revision.kind === "disabled") return null;
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        {weekdays.map((day, index) => (
          <DayDetails key={day} label={t(day)} bands={revision.weekdays[index]} />
        ))}
      </div>
      {revision.exceptions.length > 0 && (
        <section className="space-y-1">
          <h3 className="text-sm font-medium">{t("exceptions")}</h3>
          {revision.exceptions
            .toSorted((a, b) => a.day.localeCompare(b.day))
            .map((exception) => (
              <DayDetails key={exception.day} label={exception.day} bands={exception.bands} />
            ))}
        </section>
      )}
    </div>
  );
}
