import { useQuery } from "@tanstack/react-query";
import { Camera, Printer } from "lucide-react";
import {
  cameraChoices,
  printerLevels,
  type CameraChoice,
  type PrinterChoice,
} from "@/components/settings/access-levels";
import { AccessMenu } from "@/components/settings/access-menu";
import { useAccessChange } from "@/components/settings/use-access-change";
import { SettingsCard, SettingsEmptyRow } from "@/components/settings-card";
import { ErrorState } from "@/components/ui/error-state";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { userPrintersOptions } from "@/lib/queries/settings-access";
import type { UserPrinterAccess } from "@/types";

function PrinterRow({ userId, row }: { userId: number; row: UserPrinterAccess }) {
  useUiLocale();
  const access = useAccessChange(userId);
  const role: PrinterChoice =
    (access.pending?.kind === "printer" ? access.pending.role : row.role) ?? "none";
  const camera: CameraChoice =
    (access.pending?.kind === "camera" ? access.pending.role : row.camera_role) ?? "none";
  return (
    <div role="listitem" className="settings-list-row">
      <div className="flex items-center gap-3">
        <Printer className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0">
          <p className="text-sm font-medium">{row.name}</p>
          <p className="text-field text-muted-foreground">{row.group ?? uiText("Ungrouped")}</p>
        </div>
      </div>
      <div>
        {camera !== "none" && (
          <span className="me-2 inline-flex items-center gap-1.5 text-field text-muted-foreground">
            <Camera className="size-3.5" aria-hidden />
            {camera === "view" ? uiText("View cameras") : uiText("Manage cameras")}
          </span>
        )}
        <AccessMenu
          label={uiText("Access to {name}", { name: row.name })}
          value={role}
          levels={printerLevels()}
          muted={role === "none"}
          disabled={access.busy}
          onChange={(next) =>
            void access.apply({
              kind: "printer",
              printerId: row.printer_id,
              role: next === "none" ? null : next,
            })
          }
        >
          {(close) => (
            <div
              role="group"
              aria-label={uiText("Cameras")}
              className="-mx-1 mt-1 border-t border-border px-3.5 pb-2.5 pt-2"
            >
              <p className="mb-1.5 text-field text-muted-foreground">{uiText("Cameras")}</p>
              <div className="settings-access-cameras">
                {cameraChoices().map((choice) => (
                  <button
                    key={choice.value}
                    type="button"
                    role="menuitemradio"
                    aria-checked={choice.value === camera}
                    onClick={() => {
                      close();
                      if (choice.value !== camera)
                        void access.apply({
                          kind: "camera",
                          printerId: row.printer_id,
                          role: choice.value === "none" ? null : choice.value,
                        });
                    }}
                  >
                    {choice.label}
                  </button>
                ))}
              </div>
            </div>
          )}
        </AccessMenu>
      </div>
    </div>
  );
}

export function UserPrintersCard({ userId }: { userId: number }) {
  useUiLocale();
  const { user } = useAuth();
  const printers = useQuery(userPrintersOptions(user?.is_superuser ? user.id : null, userId));
  return (
    <SettingsCard
      title={uiText("Printers")}
      description={uiText("Every printer in this Vault. Each level includes the ones before it.")}
    >
      {printers.isPending ? (
        <p role="status" className="py-4 text-sm text-muted-foreground">
          {uiText("Loading…")}
        </p>
      ) : printers.isError ? (
        <ErrorState
          layout="inline"
          className="my-4"
          title={uiText("Printer access could not be loaded.")}
          message={userMessage(printers.error)}
          onRetry={() => void printers.refetch()}
          retrying={printers.isFetching}
        />
      ) : printers.data.length === 0 ? (
        <SettingsEmptyRow>{uiText("No printers have been added yet.")}</SettingsEmptyRow>
      ) : (
        <div role="list" aria-label={uiText("Printers")} className="settings-list">
          {printers.data.map((row) => (
            <PrinterRow key={row.printer_id} userId={userId} row={row} />
          ))}
        </div>
      )}
    </SettingsCard>
  );
}
