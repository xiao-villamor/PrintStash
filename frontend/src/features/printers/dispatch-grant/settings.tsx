import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import {
  PrinterSettingsSection,
  PrinterSettingToggle,
} from "@/components/printer-settings/printer-settings-layout";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import type { DispatchGrant } from "@/lib/api/dispatch-grant";
import { remedy } from "@/features/printers/observed/diagnosis/remedy";
import { useObservedText } from "@/features/printers/observed/text";
import { useAuth } from "@/lib/auth-context";
import { parseApiError, userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { currentLocale } from "@/lib/locale";
import type { PrinterProvider, PrinterRead } from "@/types";
import { describeEvidence } from "./evidence";
import { dispatchGrantOptions, useDispatchGrantCommands } from "./queries";

type GrantedPrinter = Pick<PrinterRead, "id" | "name" | "provider">;

const GUIDE =
  "https://github.com/xiao-villamor/PrintStash/blob/main/docs/provider-support.md#native-lan-queues";

/** Whether PrintStash may send to a printer it otherwise only watches. */
export function PrinterDispatchGrantSettings({ printer }: { printer: GrantedPrinter }) {
  const { t } = useI18n();
  const query = useQuery(dispatchGrantOptions(printer.id));
  return (
    <PrinterSettingsSection
      compact={false}
      id="dispatchGrant"
      label={t("dispatchGrant.title")}
      title={t("dispatchGrant.title")}
    >
      {query.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("Loading…")}
        </p>
      )}
      {query.isError && !query.data && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 text-sm">
          {userMessage(query.error)}
          <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
            {t("Retry")}
          </Button>
        </div>
      )}
      {query.data && <Permission printer={printer} grant={query.data} />}
    </PrinterSettingsSection>
  );
}

/** The printer's own answer explains itself; anything else uses the app's error copy. */
function useRefusalText(provider: PrinterProvider) {
  const explain = useObservedText();
  return (error: Error) => {
    const advice = remedy(parseApiError(error).code, provider);
    return explain && advice !== "remedy.other" ? explain(advice) : userMessage(error);
  };
}

function Permission({ printer, grant }: { printer: GrantedPrinter; grant: DispatchGrant }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const { allow, withdraw } = useDispatchGrantCommands(printer.id);
  const refusal = useRefusalText(printer.provider);
  const [confirming, setConfirming] = useState<string | null>(null);
  const { state, address } = grant;
  const granted = state === "granted";
  const byServer = state === "enabled_by_server" || state === "needs_server";
  const mayChange = Boolean(user?.is_superuser) && !byServer && (granted || address !== null);
  const failure = allow.error ?? withdraw.error;
  const machines = new Intl.ListFormat(currentLocale(), { type: "conjunction" }).format(
    grant.machines,
  );

  function change(enabled: boolean) {
    allow.reset();
    withdraw.reset();
    if (enabled) setConfirming(address);
    else withdraw.mutate();
  }

  return (
    <>
      <PrinterSettingToggle
        compact={false}
        title={t("dispatchGrant.allow")}
        description={t("dispatchGrant.allowHelp")}
        checked={granted ? !withdraw.isPending : state === "enabled_by_server"}
        onChange={change}
        disabled={!mayChange || withdraw.isPending}
      />
      <StateNote grant={grant} mayDecide={Boolean(user?.is_superuser)} />
      {failure && confirming === null && (
        <p role="alert" className="text-sm text-destructive">
          {refusal(failure)}
        </p>
      )}
      <div className="space-y-1 border-t border-border pt-4 text-sm text-muted-foreground">
        <p>{t("dispatchGrant.machines", { machines })}</p>
        {describeEvidence(grant.evidence).map((line) => (
          <p key={line}>{line}</p>
        ))}
      </div>
      {confirming !== null && (
        <ConfirmModal
          open
          title={t("dispatchGrant.confirmTitle", { name: printer.name })}
          description={t("dispatchGrant.confirmHelp", { address: confirming })}
          confirmLabel={t("dispatchGrant.confirm")}
          variant="default"
          busy={allow.isPending}
          onClose={() => setConfirming(null)}
          onConfirm={() => allow.mutate(confirming, { onSettled: () => setConfirming(null) })}
        >
          <p className="text-sm">
            {t(
              grant.evidence.some(
                ({ action, level }) => action === "start" && level === "emulator_only",
              )
                ? "dispatchGrant.confirmUntried"
                : "dispatchGrant.confirmWatch",
            )}
          </p>
        </ConfirmModal>
      )}
    </>
  );
}

function StateNote({ grant, mayDecide }: { grant: DispatchGrant; mayDecide: boolean }) {
  const { t } = useI18n();
  switch (grant.state) {
    case "enabled_by_server":
      return <Note>{t("dispatchGrant.server")}</Note>;
    case "needs_server":
      return (
        <Note>
          {t("dispatchGrant.needsServer")}{" "}
          <a href={GUIDE} target="_blank" rel="noreferrer" className="text-primary hover:underline">
            {t("dispatchGrant.guide")}
          </a>
        </Note>
      );
    case "granted":
    case "off":
    case "connection_changed":
      return (
        <>
          {grant.state === "connection_changed" && (
            <p role="status" className="text-sm text-warning">
              {t("dispatchGrant.changed")}
            </p>
          )}
          {grant.address === null && <Note>{t("dispatchGrant.incomplete")}</Note>}
          {!mayDecide && <Note>{t("dispatchGrant.superuserOnly")}</Note>}
        </>
      );
  }
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-muted-foreground">{children}</p>;
}
