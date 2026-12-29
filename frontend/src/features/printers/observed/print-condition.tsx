import { CircleAlert, ExternalLink, Info } from "lucide-react";

import type { PrinterFault, PrinterSnapshot } from "@/types/printers";
import { useObservedText, type ObservedText } from "./text";

const BAMBU_WIKI = "https://wiki.bambulab.com/en";

function faultPage(code: string): string {
  return code.length > 9
    ? `${BAMBU_WIKI}/x1/troubleshooting/hmscode/${code}`
    : `${BAMBU_WIKI}/hms/home`;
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
          <a
            href={faultPage(fault.code)}
            target="_blank"
            rel="noreferrer"
            aria-label={t("faults.lookUp", { code: fault.code })}
            className="inline-flex items-center gap-1 font-mono underline underline-offset-2 hover:text-foreground"
          >
            {fault.code}
            <ExternalLink className="size-3" aria-hidden="true" />
          </a>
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
