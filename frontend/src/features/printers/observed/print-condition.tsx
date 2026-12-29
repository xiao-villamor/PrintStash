import { CircleAlert, ExternalLink, Info, Wrench } from "lucide-react";

import type { PrinterFault, PrinterSnapshot } from "@/types/printers";
import { codePage, codeSearch, type CodeOwner, type CodePage } from "./code-pages";
import { useObservedText, type ObservedText } from "./text";

/** What the printer is doing inside the print, or why it stopped. */
export function PrintStageLine({ snapshot }: { snapshot: PrinterSnapshot }) {
  const t = useObservedText();
  const stage = snapshot.print_stats?.stage;
  if (!t || !stage) return null;
  const stopped = stage.startsWith("paused_");
  return (
    <p className={`break-words text-sm ${stopped ? "font-medium text-warning" : ""}`}>
      {t(`stage.${stage}`)}
    </p>
  );
}

function FaultCode({ code, page, t }: { code: string; page: CodePage | null; t: ObservedText }) {
  if (!page) return <span className="font-mono">{code}</span>;
  return (
    <a
      href={page.url}
      target="_blank"
      rel="noreferrer"
      aria-label={t("faults.lookUp", { code, maker: page.maker })}
      className="inline-flex items-center gap-1 font-mono underline underline-offset-2 hover:text-foreground"
    >
      {code}
      <ExternalLink className="size-3" aria-hidden="true" />
    </a>
  );
}

function Fault({
  fault,
  printer,
  t,
}: {
  fault: PrinterFault;
  printer: CodeOwner;
  t: ObservedText;
}) {
  const notice = fault.severity === "notice";
  const Icon = notice ? Info : CircleAlert;
  const tone =
    fault.severity === "common"
      ? "text-warning"
      : notice
        ? "text-muted-foreground"
        : "text-destructive";
  return (
    <li className="flex min-w-0 items-start gap-2 text-sm">
      <Icon className={`mt-0.5 size-4 shrink-0 ${tone}`} aria-hidden="true" />
      <div className="min-w-0">
        <p className="break-words">{t(`fault.${fault.cause ?? fault.part ?? "printer"}`)}</p>
        <p className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
          {fault.severity && <span>{t(`severity.${fault.severity}`)}</span>}
          <FaultCode code={fault.code} page={codePage(printer, fault.code)} t={t} />
        </p>
      </div>
    </li>
  );
}

/** Every fault the printer keeps active, in words, with its code for looking it up. */
export function PrinterFaults({
  printer,
  snapshot,
}: {
  printer: CodeOwner;
  snapshot: PrinterSnapshot;
}) {
  const t = useObservedText();
  const faults = snapshot.faults?.active ?? [];
  if (!t || faults.length === 0) return null;
  return (
    <ul aria-label={t("faults.title")} className="space-y-2 border-t border-border pt-2">
      {faults.map((fault) => (
        <Fault key={fault.code} fault={fault} printer={printer} t={t} />
      ))}
    </ul>
  );
}

/** The upkeep the printer asks for. The machine works, so none of it is a fault. */
export function PrinterMaintenance({
  printer,
  snapshot,
}: {
  printer: CodeOwner;
  snapshot: PrinterSnapshot;
}) {
  const t = useObservedText();
  const asked = snapshot.faults?.maintenance ?? [];
  if (!t || asked.length === 0) return null;
  return (
    <section className="printer-desk-section" aria-label={t("maintenance.title")}>
      <div className="printer-desk-heading">
        <h2>{t("maintenance.title")}</h2>
      </div>
      <ul className="space-y-2">
        {asked.map(({ code, task }) => (
          <li key={code} className="flex min-w-0 items-start gap-2 text-sm">
            <Wrench className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <div className="min-w-0">
              <p className="break-words">{t(`maintenance.${task}`)}</p>
              <p className="text-xs text-muted-foreground">
                <FaultCode code={code} page={codeSearch(printer)} t={t} />
              </p>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
