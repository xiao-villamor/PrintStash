import { Loader2, ShieldCheck } from "lucide-react";
import { selectedOption } from "@/components/settings/settings-format";
import type { PrinterGrants } from "@/components/settings/use-printer-grants";
import type { UserAdministration } from "@/components/settings/use-user-administration";
import { SettingsCard } from "@/components/settings-card";
import {
  SETTINGS_BUTTON as BTN_SECONDARY,
  SETTINGS_BUTTON_PRIMARY as BTN_PRIMARY,
  SETTINGS_FIELD as INPUT,
} from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { CameraGrantField } from "@/features/printers/cameras";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { PrinterRole } from "@/types";

const PRINTER_ROLES = [
  "view",
  "print",
  "control",
  "admin",
] as const satisfies readonly PrinterRole[];

interface PrinterAccessProps {
  grants: PrinterGrants;
  accounts: UserAdministration;
}

function PrinterGrantForm({ grants, accounts }: PrinterAccessProps) {
  useUiLocale();
  const { printersQuery, selectedRead, busy } = grants;
  return (
    <>
      <div className="settings-access-fields">
        <label className="settings-preference-row">
          <span className="text-field font-medium text-foreground">{uiText("User")}</span>
          <select
            value={grants.accountId}
            onChange={(event) =>
              grants.chooseUser(event.target.value ? Number(event.target.value) : "")
            }
            className={INPUT}
            disabled={accounts.query.isError || accounts.query.isPending}
          >
            <option value="">{uiText("Choose printer user")}</option>
            {accounts.members.map((row) => (
              <option key={row.id} value={row.id}>
                {row.username}
              </option>
            ))}
          </select>
        </label>
        <label className="settings-preference-row">
          <span className="text-field font-medium text-foreground">{uiText("Printer")}</span>
          <select
            value={grants.printerId}
            onChange={(event) =>
              grants.choosePrinter(event.target.value ? Number(event.target.value) : "")
            }
            className={INPUT}
            disabled={
              accounts.query.isError ||
              accounts.query.isPending ||
              !grants.accountId ||
              printersQuery.isPending ||
              printersQuery.isError
            }
          >
            <option value="">{uiText("Select printer")}</option>
            {grants.printers.map((row) => (
              <option key={row.id} value={row.id}>
                {row.name}
              </option>
            ))}
          </select>
        </label>
        <div className="settings-preference-row">
          <span>
            <label htmlFor="printer-access-role">{uiText("Role")}</label>
            <span id="printer-access-role-hint" className="settings-row-hint sr-only">
              {uiText(
                "View: status and history · Print: send and start jobs · Control: pause, cancel, temperatures, homing, emergency stop · Admin: settings, files, routing, and maintenance",
              )}
            </span>
          </span>
          <select
            id="printer-access-role"
            aria-describedby="printer-access-role-hint"
            value={grants.role}
            onChange={(event) => grants.setRole(selectedOption(PRINTER_ROLES, event.target.value))}
            className={INPUT}
            disabled={
              accounts.query.isError ||
              accounts.query.isPending ||
              !grants.accountId ||
              !grants.printerId ||
              !selectedRead?.isSuccess ||
              selectedRead.isError ||
              printersQuery.isPending ||
              printersQuery.isError
            }
          >
            <option value="view">{uiText("View")}</option>
            <option value="print">{uiText("Print")}</option>
            <option value="control">{uiText("Control")}</option>
            <option value="admin">{uiText("Admin")}</option>
          </select>
        </div>
        <button
          type="button"
          onClick={grants.save}
          disabled={
            accounts.query.isError ||
            accounts.query.isPending ||
            !grants.accountId ||
            !grants.printerId ||
            busy !== null ||
            printersQuery.isError ||
            !selectedRead?.isSuccess ||
            selectedRead.isError
          }
          className={`${BTN_PRIMARY} settings-access-submit`}
        >
          {busy === "save" ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <ShieldCheck className="h-3.5 w-3.5" />
          )}
          {uiText("Save")}
        </button>
      </div>
      {grants.accountId && grants.printerId && (
        <CameraGrantField
          key={`${grants.printerId}:${grants.accountId}`}
          printer={Number(grants.printerId)}
          user={Number(grants.accountId)}
        />
      )}
    </>
  );
}

function PrinterRoleLegend() {
  useUiLocale();
  return (
    <dl className="grid gap-2 @min-[32rem]:grid-cols-2 @min-[60rem]:grid-cols-4">
      {[
        {
          key: "view",
          role: uiText("View"),
          detail: uiText("Status and history"),
        },
        {
          key: "print",
          role: uiText("Print"),
          detail: uiText("Send and start jobs"),
        },
        {
          key: "control",
          role: uiText("Control"),
          detail: uiText("Pause, cancel, temperatures, homing, emergency stop"),
        },
        {
          key: "admin",
          role: uiText("Admin"),
          detail: uiText("Settings, files, routing, and maintenance"),
        },
      ].map(({ key, role, detail }) => (
        <div key={key} className="rounded-md border border-border bg-muted/30 px-3 py-2">
          <dt className="text-sm font-semibold">{role}</dt>
          <dd className="mt-0.5 text-sm text-muted-foreground">{detail}</dd>
        </div>
      ))}
    </dl>
  );
}

function PrinterReadStates({ grants }: { grants: PrinterGrants }) {
  const { t } = useI18n();
  const { printersQuery } = grants;
  return (
    <>
      {printersQuery.isError && (
        <div role="alert" className="flex items-center gap-2 text-sm">
          <p>{t("settings.accessPrintersFailed")}</p>
          <Button size="sm" variant="outline" onClick={() => void printersQuery.refetch()}>
            {t("Retry")}
          </Button>
        </div>
      )}
      {printersQuery.isPending && <p role="status">{t("Loading…")}</p>}
      {grants.accountId &&
        grants.reads.map(({ printer, query }) =>
          query.isError ? (
            <div key={printer.id} role="alert" className="flex items-center gap-2 text-sm">
              <p>{t("settings.accessPrinterFailed", { name: printer.name })}</p>
              <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
                {t("Retry")}
              </Button>
            </div>
          ) : query.isPending ? (
            <p key={printer.id} role="status">
              {t("settings.accessPrinterLoading", { name: printer.name })}
            </p>
          ) : null,
        )}
    </>
  );
}

function PrinterGrantList({ grants, accounts }: PrinterAccessProps) {
  useUiLocale();
  const { printersQuery, permissions, busy } = grants;
  const printerById = new Map(grants.printers.map((row) => [row.id, row]));
  return (
    <div role="list" aria-label={uiText("Printer access")} className="border-t border-border">
      {!grants.accountId ? (
        <p className="py-4 text-sm text-muted-foreground">
          {uiText("Select a user to review printer grants.")}
        </p>
      ) : printersQuery.isError ||
        printersQuery.isPending ||
        (grants.reads.some(({ query }) => query.isError || query.isPending) &&
          permissions.length === 0) ? null : permissions.length === 0 ? (
        <p className="py-4 text-sm text-muted-foreground">
          {grants.account?.username ?? uiText("User")}
          {uiText(" has no direct printer access.")}
        </p>
      ) : (
        permissions.map((row) => {
          const printer = printerById.get(row.printer_id);
          const busyKey = `${row.printer_id}:${row.user_id}`;
          return (
            <div key={busyKey} role="listitem" className="settings-list-row">
              <div className="min-w-0">
                <p className="settings-list-title truncate">
                  {printer?.name ??
                    uiText("Printer #{value1}", {
                      value1: String(row.printer_id),
                    })}
                </p>
                <p className="settings-list-meta">{printer?.group || uiText("Ungrouped")}</p>
              </div>
              <div>
                <span className="settings-status">{row.role}</span>
                <button
                  type="button"
                  onClick={() => grants.remove(row.printer_id, row.user_id)}
                  disabled={
                    accounts.query.isError ||
                    accounts.query.isPending ||
                    busy !== null ||
                    printersQuery.isError ||
                    grants.reads.find(({ printer }) => printer.id === row.printer_id)?.query.isError
                  }
                  className={cn(BTN_SECONDARY, "text-destructive")}
                  aria-label={uiText("Remove printer access")}
                >
                  {busy === busyKey && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  {uiText("Remove")}
                </button>
              </div>
            </div>
          );
        })
      )}
    </div>
  );
}

export function PrinterAccessCard({ grants, accounts }: PrinterAccessProps) {
  useUiLocale();
  return (
    <SettingsCard
      title={uiText("Printer access")}
      description={uiText(
        "Grant access per printer. Roles build from view to print, machine control, and administration.",
      )}
    >
      <div className="space-y-4 py-4">
        <PrinterGrantForm grants={grants} accounts={accounts} />
        <PrinterRoleLegend />
        <PrinterReadStates grants={grants} />
        <PrinterGrantList grants={grants} accounts={accounts} />
      </div>
    </SettingsCard>
  );
}
