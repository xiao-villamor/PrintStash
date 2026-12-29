import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { printerMessagesOptions } from "@/features/printers/queries";
import { userMessage } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import type { PrinterProvider } from "@/types";
import type { PrinterMessage } from "@/types/printers";
import { useObservedText, type ObservedText } from "../text";
import { remedy } from "./remedy";

const KEPT_MESSAGES = 100;

function MessageRow({
  message: { at, kind, content, withheld, problem },
  provider,
  t,
}: {
  message: PrinterMessage;
  provider: PrinterProvider;
  t: ObservedText;
}) {
  return (
    <li className="space-y-1 py-2 text-xs">
      <p className="flex flex-wrap gap-x-3 text-muted-foreground">
        <time dateTime={at} className="font-mono tabular-nums">
          {parseApiInstant(at)?.toLocaleTimeString(currentLocale())}
        </time>
        <span className={kind === "problem" ? "text-destructive" : ""}>
          {t(`messages.kind.${kind}`)}
        </span>
        {withheld > 0 && <span>{t("messages.withheld", { count: withheld })}</span>}
      </p>
      {problem && <p className="text-sm">{t(remedy(problem, provider))}</p>}
      {content && <code className="block break-all">{JSON.stringify(content)}</code>}
    </li>
  );
}

function MessageRows({
  printerId,
  provider,
  t,
}: {
  printerId: number;
  provider: PrinterProvider;
  t: ObservedText;
}) {
  const { data, error, isFetching, refetch } = useQuery(printerMessagesOptions(printerId));
  const messages = data?.messages.toReversed() ?? [];
  return (
    <>
      <Button size="xs" variant="outline" loading={isFetching} onClick={() => void refetch()}>
        {t("messages.refresh")}
      </Button>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {userMessage(error)}
        </p>
      )}
      {data && messages.length === 0 && (
        <p className="text-sm">{t(data.heard_here ? "messages.empty" : "messages.elsewhere")}</p>
      )}
      {messages.length > 0 && (
        <ol
          tabIndex={0}
          aria-label={t("messages.title")}
          className="max-h-96 divide-y divide-border overflow-y-auto rounded-md border border-border px-3"
        >
          {messages.map((message, index) => (
            <MessageRow
              key={`${message.at}:${messages.length - index}`}
              message={message}
              provider={provider}
              t={t}
            />
          ))}
        </ol>
      )}
    </>
  );
}

/** What the printer said lately, newest first, read only when someone opens it. */
export function PrinterMessageLog({
  printerId,
  provider,
}: {
  printerId: number;
  provider: PrinterProvider;
}) {
  const t = useObservedText();
  const [open, setOpen] = useState(false);
  if (!t) return null;
  return (
    <section aria-label={t("messages.title")} className="printer-sections-panel">
      <header>
        <h2>{t("messages.title")}</h2>
        {!open && (
          <Button size="xs" variant="outline" onClick={() => setOpen(true)}>
            {t("messages.show")}
          </Button>
        )}
      </header>
      <div className="printer-sections-body space-y-2">
        <p className="text-sm text-muted-foreground">
          {t("messages.about", { count: KEPT_MESSAGES })}
        </p>
        {open && <MessageRows printerId={printerId} provider={provider} t={t} />}
      </div>
    </section>
  );
}
