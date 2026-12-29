import { CircleAlert, ExternalLink, Info, Wrench } from "lucide-react";

import type { PrinterFault, PrinterSnapshot } from "@/types/printers";
import { useObservedText, type ObservedText } from "./text";

const BAMBU_WIKI = "https://wiki.bambulab.com/en";
const CODE_SEARCH = `${BAMBU_WIKI}/hms/home`;

function faultPage(code: string): string {
  return code.length > 9 ? `${BAMBU_WIKI}/x1/troubleshooting/hmscode/${code}` : CODE_SEARCH;
}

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

function CodeLink({ code, page, t }: { code: string; page: string; t: ObservedText }) {
  return (
    <a
      href={page}
      target="_blank"
      rel="noreferrer"
      aria-label={t("faults.lookUp", { code })}
      className="inline-flex items-center gap-1 font-mono underline underline-offset-2 hover:text-foreground"
    >
      {code}
      <ExternalLink className="size-3" aria-hidden="true" />
    </a>
  );
}

function Fault({ fault, t }: { fault: PrinterFault; t: ObservedText }) {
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
          <CodeLink code={fault.code} page={faultPage(fault.code)} t={t} />
        </p>
      </div>
    </li>
  );
}

/** Every fault the printer keeps active, in words, with its code for looking it up. */
export function PrinterFaults({ snapshot }: { snapshot: PrinterSnapshot }) {
  const t = useObservedText();
  const faults = snapshot.faults?.active ?? [];
  if (!t || faults.length === 0) return null;
  return (
    <ul aria-label={t("faults.title")} className="space-y-2 border-t border-border pt-2">
      {faults.map((fault) => (
        <Fault key={fault.code} fault={fault} t={t} />
      ))}
    </ul>
  );
}

/** The upkeep the printer asks for. The machine works, so none of it is a fault. */
export function PrinterMaintenance({ snapshot }: { snapshot: PrinterSnapshot }) {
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
                <CodeLink code={code} page={CODE_SEARCH} t={t} />
              </p>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
