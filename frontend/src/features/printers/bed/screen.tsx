import { CircleCheck, WifiOff, LockKeyhole, Printer, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { upcomingStart } from "@/features/printers/start-schedule";
import { parseApiError, userMessage } from "@/lib/errors";
import { formatDuration, timeAgo } from "@/lib/format";
import { Link } from "@/lib/link";
import { knownUiText, uiText } from "@/lib/locale";
import { hasUnknownOutcome } from "@/lib/print-outcome";
import { queueHoldLabel } from "@/lib/queue-holds";
import type { PrinterStatus, PrintJobRead } from "@/types";
import { useBedText, type BedText } from "./text";
import { useBed, useBedConfirmation, type BedRead, type Confirmation } from "./use-bed";
import type { BedView, FleetRow, NextPrint } from "./view";

type ReadyBed = Extract<BedRead, { status: "ready" }>;

const STATUSES: readonly PrinterStatus[] = [
  "ready",
  "printing",
  "paused",
  "error",
  "offline",
  "unknown",
];

function Screen({ children }: { children: ReactNode }) {
  return (
    <main className="min-h-dvh bg-background text-foreground">
      <div className="mx-auto flex min-h-dvh w-full max-w-md flex-col gap-5 px-5 py-8">
        {children}
      </div>
    </main>
  );
}

function Notice({
  icon: Icon,
  title,
  children,
  action,
}: {
  icon: LucideIcon;
  title: string;
  children: ReactNode;
  action: ReactNode;
}) {
  return (
    <Screen>
      <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
        <Icon className="size-10 text-muted-foreground" strokeWidth={1.5} aria-hidden />
        <h1 className="text-balance text-xl font-semibold">{title}</h1>
        <p className="text-pretty text-base text-muted-foreground">{children}</p>
      </div>
      {action}
    </Screen>
  );
}

const wide = "h-12 w-full text-base";

function LeaveLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Button asChild variant="outline" className={wide}>
      <Link href={href}>{children}</Link>
    </Button>
  );
}

function endedText(print: PrintJobRead, text: BedText): string {
  if (hasUnknownOutcome(print)) return text("ended.unknown");
  switch (print.state) {
    case "failed":
      return text("ended.failed");
    case "cancelled":
      return text("ended.cancelled");
    default:
      return text("ended.completed");
  }
}

function nextDetail(next: NextPrint, bedFirst: boolean, text: BedText): string | null {
  switch (next.kind) {
    case "none":
      return text("next.none");
    case "drained":
      return text("next.drained");
    case "maintenance":
      return text("next.maintenance");
    case "held":
      return queueHoldLabel(next.code);
    case "blocked":
      return knownUiText(next.code);
    case "scheduled":
      return upcomingStart(next.at);
    case "offline":
      return text("next.offline");
    case "error":
      return knownUiText("printer_reports_error");
    case "ready":
      return text(bedFirst ? "next.after" : "next.soon");
  }
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid gap-2 border-t border-border pt-4">
      <h2 className="text-sm text-muted-foreground">{title}</h2>
      {children}
    </section>
  );
}

function PrintName({ children }: { children: ReactNode }) {
  return <p className="line-clamp-4 wrap-anywhere text-lg font-semibold">{children}</p>;
}

function ConfirmationResult({
  confirmation,
  waiting,
  text,
}: {
  confirmation: Confirmation | null;
  waiting: boolean;
  text: BedText;
}) {
  return (
    <div role="status">
      {confirmation && (
        <p className="mt-5 flex items-start gap-3 text-xl font-semibold">
          <CircleCheck
            className={`mt-0.5 size-6 shrink-0 ${confirmation === "confirmed" ? "text-success" : "text-muted-foreground"}`}
            aria-hidden
          />
          {text(
            confirmation === "confirmed"
              ? "done.confirmed"
              : waiting
                ? "done.newer"
                : "done.answered",
          )}
        </p>
      )}
    </div>
  );
}

function WaitingPrints({ prints, text }: { prints: PrintJobRead[]; text: BedText }) {
  return (
    <Section title={text("waiting.title")}>
      <ul className="grid gap-3">
        {prints.map((print) => (
          <li key={print.id}>
            <PrintName>{print.display_name}</PrintName>
            <p className="text-sm text-muted-foreground">
              {endedText(print, text)}
              {print.finished_at && ` · ${timeAgo(print.finished_at)}`}
            </p>
          </li>
        ))}
      </ul>
    </Section>
  );
}

function CurrentPrint({
  row,
  reported,
  asks,
  text,
}: {
  row: FleetRow;
  reported: Extract<BedView, { kind: "busy" }>["reported"];
  asks: boolean;
  text: BedText;
}) {
  const left = row.remaining_minutes ? formatDuration(row.remaining_minutes * 60) : null;
  return (
    <Section title={text(`busy.${reported}`)}>
      <PrintName>{row.current_job_name ?? uiText("Print name not reported")}</PrintName>
      {left && (
        <p className="text-sm text-muted-foreground">
          {uiText("Time remaining")} · {left}
        </p>
      )}
      <p className="text-base">{text(asks ? "busy.how" : "free.never")}</p>
    </Section>
  );
}

function Bed({
  read: { printer, row, bed, next },
  answer: { confirmation, pending, error, confirm },
  text,
}: {
  read: ReadyBed;
  answer: ReturnType<typeof useBedConfirmation>;
  text: BedText;
}) {
  const waiting = bed.kind === "waiting";
  const bedFirst = waiting || (bed.kind === "busy" && printer.operator_release_required);
  const detail = nextDetail(next, bedFirst, text);
  const mayConfirm = printer.access.can_print;
  return (
    <Screen>
      <div>
        <header className="grid gap-2">
          <h1 className="line-clamp-4 wrap-anywhere text-2xl font-semibold tracking-tight">
            {printer.name}
          </h1>
          <div>
            <PrinterStatusBadge
              status={STATUSES.find((status) => status === row.status) ?? "unknown"}
            />
          </div>
        </header>
        <ConfirmationResult confirmation={confirmation} waiting={waiting} text={text} />
      </div>
      {waiting && <WaitingPrints prints={bed.prints} text={text} />}
      {bed.kind === "busy" && (
        <CurrentPrint
          row={row}
          reported={bed.reported}
          asks={printer.operator_release_required}
          text={text}
        />
      )}
      {bed.kind === "free" && !confirmation && (
        <Section title={text("free.title")}>
          <p className="text-base">
            {text(printer.operator_release_required ? "free.how" : "free.never")}
          </p>
        </Section>
      )}
      <Section title={text("next.title")}>
        {"name" in next && <PrintName>{next.name}</PrintName>}
        {detail && <p className="text-base">{detail}</p>}
      </Section>
      <div className="mt-auto grid gap-3 pt-4">
        {waiting && error && (
          <p role="alert" className="text-base text-destructive">
            {parseApiError(error).status === 0 ? text("unanswered") : userMessage(error)}
          </p>
        )}
        {waiting && !mayConfirm && <p className="text-base">{text("waiting.viewOnly")}</p>}
        {waiting && mayConfirm && (
          <>
            <p className="text-center text-sm text-muted-foreground">{text("waiting.how")}</p>
            <Button
              className="h-14 w-full text-base"
              loading={pending}
              onClick={() => confirm(bed.prints.map(({ id }) => id))}
            >
              {text("waiting.confirm")}
            </Button>
          </>
        )}
        <LeaveLink href={`/printers/${printer.id}`}>{text("open")}</LeaveLink>
      </div>
    </Screen>
  );
}

/** What the label on a printer opens on a phone. Nothing happens until the person confirms. */
export function BedScreen({ printerId }: { printerId: number }) {
  const text = useBedText();
  const read = useBed(printerId);
  const answer = useBedConfirmation(read);
  if (!text || read.status === "loading")
    return (
      <Screen>
        <div aria-busy="true" className="grid gap-5">
          <Skeleton className="h-8 w-3/4" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      </Screen>
    );
  switch (read.status) {
    case "gone":
    case "denied":
      return (
        <Notice
          icon={read.status === "gone" ? Printer : LockKeyhole}
          title={text(`${read.status}.title`)}
          action={<LeaveLink href="/">{text("home")}</LeaveLink>}
        >
          {text(`${read.status}.how`)}
        </Notice>
      );
    case "unreachable":
      return (
        <Notice
          icon={WifiOff}
          title={text("unreachable.title")}
          action={
            <Button className={wide} variant="outline" onClick={read.retry}>
              {uiText("Retry")}
            </Button>
          }
        >
          {text("unreachable.how")}
        </Notice>
      );
    case "ready":
      return <Bed read={read} answer={answer} text={text} />;
  }
}
