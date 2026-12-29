import { useEffect, useRef, useState } from "react";
import { Eye, EyeOff } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import type { DiscoveredPrinter } from "@/lib/api/printer-discovery";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

import { candidateDetail, candidateName } from "./candidate";
import { NetworkSearch } from "./network-search";
import { useDismissDiscovered, useLivePrinterDiscovery, useStartDiscovery } from "./queries";
import { discoveryText as t } from "./text";

function FoundPrinter({
  printer,
  busy,
  onChoose,
  onDismiss,
}: {
  printer: DiscoveredPrinter;
  busy: boolean;
  onChoose: () => void;
  onDismiss: () => void;
}) {
  const name = candidateName(printer);
  const label = printer.dismissed ? t("restore", { name }) : t("dismiss", { name });
  const Icon = printer.dismissed ? Eye : EyeOff;
  return (
    <li className="flex items-center gap-2 px-3 py-2">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium" title={name}>
          {name}
        </p>
        <p className="truncate text-xs text-muted-foreground" title={candidateDetail(printer)}>
          {candidateDetail(printer)}
        </p>
      </div>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        aria-label={label}
        title={label}
        disabled={busy}
        onClick={onDismiss}
      >
        <Icon className="size-4" aria-hidden />
      </Button>
      <Button
        type="button"
        size="sm"
        variant="outline"
        aria-label={t("add", { name })}
        onClick={onChoose}
      >
        {uiText("Add")}
      </Button>
    </li>
  );
}

/** Printers PrintStash saw nearby, on top of the form that adds one by hand. */
export function FoundPrinters({ onChoose }: { onChoose: (printer: DiscoveredPrinter) => void }) {
  useUiLocale();
  const discovery = useLivePrinterDiscovery();
  const { mutate: search, ...start } = useStartDiscovery();
  const dismiss = useDismissDiscovered();
  const [hiddenShown, setHiddenShown] = useState(false);
  const listened = useRef(false);
  const data = discovery.data;
  const hears = data?.network_mode === "local";
  const searching = Boolean(data?.active_job_id);

  useEffect(() => {
    if (!hears || listened.current) return;
    listened.current = true;
    if (!searching) search({ listen_only: true });
  }, [hears, search, searching]);

  if (data?.network_mode === "off") return null;
  const visible = data?.printers.filter((printer) => !printer.dismissed) ?? [];
  const hidden = data?.printers.filter((printer) => printer.dismissed) ?? [];
  const shown = hiddenShown ? [...visible, ...hidden] : visible;
  const searched = data?.detectors.some((detector) => detector.outcome === "ran");
  const problem = start.error ?? dismiss.error;

  return (
    <section aria-label={t("title")} className="mb-5 space-y-2.5 border-b border-border pb-5">
      <div className="flex min-h-6 items-center justify-between gap-3">
        <h3 className="text-field font-semibold">{t("title")}</h3>
        {(discovery.isPending || searching) && (
          <span role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
            <Spinner size="sm" label="" />
            {t(discovery.isPending ? "loading" : "searching")}
          </span>
        )}
      </div>
      {discovery.isError && !data && (
        <div role="alert" className="flex items-center justify-between gap-3 text-sm">
          <span>{t("loadFailed")}</span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            loading={discovery.isFetching}
            onClick={() => void discovery.refetch()}
          >
            {uiText("Retry")}
          </Button>
        </div>
      )}
      {data && shown.length > 0 && (
        <ul className="max-h-64 divide-y divide-border overflow-y-auto rounded-md border border-border">
          {shown.map((printer) => (
            <FoundPrinter
              key={printer.id}
              printer={printer}
              busy={dismiss.isPending}
              onChoose={() => onChoose(printer)}
              onDismiss={() => dismiss.mutate({ id: printer.id, dismissed: !printer.dismissed })}
            />
          ))}
        </ul>
      )}
      {data && visible.length === 0 && !searching && searched && (
        <p className="text-sm text-muted-foreground">{t("empty")}</p>
      )}
      {hidden.length > 0 && (
        <Button
          type="button"
          size="xs"
          variant="ghost"
          className="-ml-3"
          aria-pressed={hiddenShown}
          onClick={() => setHiddenShown((value) => !value)}
        >
          {t(hiddenShown ? "concealHidden" : "showHidden", { count: hidden.length })}
        </Button>
      )}
      {data && (
        <NetworkSearch
          discovery={data}
          busy={start.isPending || searching}
          onSearch={(range) => search(range === undefined ? {} : { range })}
        />
      )}
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(problem)}
        </p>
      )}
    </section>
  );
}
