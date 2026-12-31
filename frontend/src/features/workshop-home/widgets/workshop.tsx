/**
 * What the workshop is doing: what needs a look, the month's prints, and
 * which models and printers carried them.
 */
import { Box, ChartColumn, CircleCheck, Printer, type LucideIcon } from "lucide-react";
import { RankingList, type RankedItem } from "@/components/statistics/ranking-list";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { formatMoney } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { printTimeText, withoutModelText } from "@/lib/statistics-readings";
import { useI18n, type MessageKey } from "@/lib/i18n";
import type { PrintStatisticsRead } from "@/types";
import type { WorkshopIncident } from "@/types/fleet-overview";
import { Note, Panel, PanelLink, ReadError } from "../panel";
import { useWorkshopFleet, useWorkshopPrintSummary, useWorkshopReads } from "../reads";
import { useStorageNotice } from "../use-storage-notice";
import { AttentionRow, RowLink, WidgetLoading } from "./row-link";

const incidentText = {
  failure_suspected: "workshop.failureSuspected",
  dispatch_outcome_unknown: "workshop.dispatchUnknown",
  paused: "workshop.paused",
  error: "workshop.printerError",
  pending_release: "workshop.releaseBed",
  blocked: "workshop.blocked",
} satisfies Record<WorkshopIncident["kind"], MessageKey>;

const incidentPriority = {
  failure_suspected: 0,
  dispatch_outcome_unknown: 1,
  error: 2,
  paused: 3,
  pending_release: 4,
  blocked: 5,
} satisfies Record<WorkshopIncident["kind"], number>;

const ON_THE_PRINTER: readonly WorkshopIncident["kind"][] = [
  "failure_suspected",
  "paused",
  "error",
];

const ATTENTION_LIMIT = 12;

/** Blocked uploads, then printer incidents by urgency, then the imports waiting for a decision. */
export function AttentionWidget() {
  const { t } = useI18n();
  const fleet = useWorkshopFleet(true, { joining: true });
  const { inbox } = useWorkshopReads();
  const storage = useStorageNotice();
  // The page asked on this visit; the widget reads that answer once it is in.
  const fleetLoading = fleet.isPending && !fleet.isError;
  const inboxLoading = !inbox.isError && !inbox.isFetchedAfterMount;
  const inboxItems = inbox.isError || inboxLoading ? [] : (inbox.data ?? []);
  const room = ATTENTION_LIMIT - (storage.notice ? 1 : 0);
  const incidents = [...(fleet.isError || fleetLoading ? [] : (fleet.data?.attention ?? []))]
    .sort((a, b) => incidentPriority[a.kind] - incidentPriority[b.kind])
    .slice(0, room - (inboxItems.length ? 1 : 0));
  const imports = inboxItems.slice(0, room - incidents.length);
  const count = ATTENTION_LIMIT - room + incidents.length + imports.length;
  const settled = !fleetLoading && !inboxLoading && storage.settled;
  return (
    <Panel title={t("workshop.attention")} status={count > 0 ? formatNumber(count) : undefined}>
      {fleet.isError && (
        <ReadError message={t("workshop.printersUnavailable")} retry={() => void fleet.refetch()} />
      )}
      {inbox.isError && (
        <ReadError message={t("workshop.inboxUnavailable")} retry={() => void inbox.refetch()} />
      )}
      {storage.failed && (
        <ReadError message={t("storageWrites.unavailable")} retry={storage.retry} />
      )}
      {!settled && count === 0 && <WidgetLoading />}
      {count > 0 ? (
        <ul className="divide-y divide-border">
          {storage.notice && (
            <li>
              {storage.notice.href ? (
                <RowLink
                  href={storage.notice.href}
                  title={storage.notice.title}
                  caption={storage.notice.help}
                  attention
                />
              ) : (
                <AttentionRow title={storage.notice.title} caption={storage.notice.help} />
              )}
            </li>
          )}
          {incidents.map((incident) => {
            const { kind, job, printer, updated_at } = incident;
            const canFocus = !ON_THE_PRINTER.includes(kind) && job?.model;
            const href = canFocus
              ? `/printers?tab=queue&job=${job.id}`
              : printer
                ? `/printers/${printer.id}`
                : null;
            const subject = job?.model?.name ?? (job ? t("build.attempt", { id: job.id }) : null);
            const title = printer?.name ?? subject ?? t("workshop.queuedPrint");
            const reason = t(incidentText[kind]);
            const caption = printer && subject ? `${subject} · ${reason}` : reason;
            return (
              <li key={`${kind}:${printer?.id ?? ""}:${job?.id ?? ""}`}>
                {href ? (
                  <RowLink
                    href={href}
                    title={title}
                    caption={caption}
                    timestamp={updated_at}
                    attention
                  />
                ) : (
                  <AttentionRow title={title} caption={caption} />
                )}
              </li>
            );
          })}
          {imports.map((item) => (
            <li key={`import:${item.id}`}>
              <RowLink
                href={`/inbox/${item.id}`}
                title={item.display_title ?? t("workshop.pendingImport")}
                caption={t(
                  item.state === "review" ? "workshop.reviewImport" : "workshop.failedImport",
                )}
                timestamp={item.updated_at}
                attention
              />
            </li>
          ))}
        </ul>
      ) : (
        settled &&
        !fleet.isError &&
        !inbox.isError &&
        !storage.failed && <Note icon={CircleCheck}>{t("workshop.nothingNeedsYou")}</Note>
      )}
    </Panel>
  );
}

function hasPrints(month: PrintStatisticsRead) {
  const { failed, cancelled } = month.outcomes;
  return month.total_prints + failed + cancelled > 0;
}

/** Finished jobs in the month: what was printed, how reliably, and what it used. */
export function PrintMonthWidget() {
  const { t } = useI18n();
  const { stats, currency } = useWorkshopPrintSummary();
  return (
    <Panel
      title={t("workshop.lastMonth")}
      action={<PanelLink href="/statistics" label={t("Statistics")} />}
    >
      {stats.isError && (
        <ReadError message={t("workshop.printsUnavailable")} retry={() => void stats.refetch()} />
      )}
      {stats.isPending && !stats.isError && <WidgetLoading />}
      {stats.data &&
        (hasPrints(stats.data) ? (
          <SummaryStrip framed={false} fill items={monthFigures(stats.data, currency, t)} />
        ) : (
          <Note icon={ChartColumn}>{t("workshop.noPrintsMonth")}</Note>
        ))}
    </Panel>
  );
}

function monthFigures(
  month: PrintStatisticsRead,
  currency: string | null,
  t: ReturnType<typeof useI18n>["t"],
): SummaryItem[] {
  const { failed } = month.outcomes;
  const decided = month.total_prints + failed;
  const days = month.cost_over_time;
  return [
    {
      label: t("Completed prints"),
      value: formatNumber(month.total_prints),
      change: null,
      better: "up",
      series: days.map((day) => day.print_count),
      seriesMax: Math.max(1, ...days.map((day) => day.print_count)),
    },
    {
      label: t("Success rate"),
      value:
        decided === 0
          ? null
          : formatNumber(month.total_prints / decided, {
              style: "percent",
              maximumFractionDigits: 1,
            }),
      change: null,
      better: "up",
    },
    { label: t("Failed"), value: formatNumber(failed), change: null, better: "down" },
    {
      label: t("Print time"),
      value: printTimeText(month.total_print_time_s, month.total_prints),
      change: null,
      better: "neither",
    },
    {
      label: t("Filament used"),
      // Statistics reads the month's filament in kilograms, so both screens agree.
      value:
        month.total_filament_g === null
          ? null
          : `${formatNumber(month.total_filament_g / 1000, { maximumFractionDigits: 2 })} kg`,
      change: null,
      better: "neither",
      series: days.map((day) => day.filament_g),
      seriesMax: Math.max(1, ...days.map((day) => day.filament_g ?? 0)),
    },
    {
      label: t("Filament cost"),
      value:
        currency === null
          ? t("stats.costUnavailable")
          : month.total_cost === null
            ? null
            : formatMoney(month.total_cost, currency),
      change: null,
      better: "neither",
    },
  ];
}

/** Statistics ranks ten of each; the panel shows the ones its cell holds. */
const RANKING_LIMIT = 10;

function Ranking({
  title,
  items,
  empty,
  note,
  icon,
}: {
  title: string;
  items: (stats: PrintStatisticsRead) => RankedItem[];
  empty: MessageKey;
  note?: (stats: PrintStatisticsRead) => string | null;
  icon: LucideIcon;
}) {
  const { t } = useI18n();
  const { stats } = useWorkshopPrintSummary();
  const ranked = stats.data ? items(stats.data) : [];
  const unnamed = stats.data && note ? note(stats.data) : null;
  return (
    <Panel title={title} status={t("workshop.lastMonth")}>
      {stats.isError && (
        <ReadError message={t("workshop.printsUnavailable")} retry={() => void stats.refetch()} />
      )}
      {stats.isPending && !stats.isError && <WidgetLoading />}
      {stats.data &&
        (ranked.length ? (
          <div className="p-4">
            <RankingList items={ranked} label={title} />
            {unnamed && <p className="pt-2 text-xs text-muted-foreground">{unnamed}</p>}
          </div>
        ) : (
          <Note icon={icon}>{unnamed ?? t(empty)}</Note>
        ))}
    </Panel>
  );
}

export function MostPrintedWidget() {
  const { t } = useI18n();
  return (
    <Ranking
      title={t("workshop.mostPrinted")}
      empty="workshop.noPrintsMonth"
      note={(stats) => withoutModelText(stats.prints_without_model)}
      icon={Box}
      items={(stats) =>
        stats.top_models.slice(0, RANKING_LIMIT).map((model) => ({
          key: String(model.model_id),
          label: model.name,
          value: model.print_count,
          shown: formatNumber(model.print_count),
          href: `/models/${model.model_id}`,
        }))
      }
    />
  );
}

export function PrinterActivityWidget() {
  const { t } = useI18n();
  return (
    <Ranking
      title={t("workshop.printerActivity")}
      empty="workshop.noPrintsMonth"
      icon={Printer}
      items={(stats) =>
        stats.top_printers.slice(0, RANKING_LIMIT).map((printer) => ({
          key: String(printer.printer_id ?? printer.name),
          label: printer.name,
          detail: printTimeText(printer.print_time_s, printer.print_count),
          value: printer.print_count,
          shown: formatNumber(printer.print_count),
          href: printer.printer_id === null ? null : `/printers/${printer.printer_id}`,
        }))
      }
    />
  );
}
