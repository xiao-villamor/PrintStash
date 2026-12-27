import { useState } from "react";
import { SettingsCard } from "@/components/settings-card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { readStartupPage, setStartupPage, type StartupPage } from "./entry";

export function StartupSetting({ layout = "settings" }: { layout?: "settings" | "setup" }) {
  const { user, verified } = useAuth();
  return user && verified === true ? (
    <StartupField key={user.id} userId={user.id} layout={layout} />
  ) : null;
}

function StartupField({ userId, layout }: { userId: number; layout: "settings" | "setup" }) {
  const { t } = useI18n();
  const [page, setPage] = useState(() => readStartupPage(userId));
  const [failed, setFailed] = useState(false);
  const params = useSearchParams();
  const router = useRouter();
  const proposal = layout === "settings" ? params.get("startup") : null;
  const requested = proposal === "home" ? "/home" : proposal === "gallery" ? "/" : null;
  const matches = params.get("account") === String(userId);

  function save(next: StartupPage) {
    const saved = setStartupPage(userId, next);
    setFailed(!saved);
    if (saved) setPage(next);
    return saved;
  }

  function dismiss() {
    const next = new URLSearchParams(params);
    next.delete("startup");
    next.delete("account");
    router.replace(`/settings?${next}`, { resetScroll: false });
  }

  const field = (
    <>
      <div
        className={
          layout === "setup"
            ? "flex items-center justify-between gap-3"
            : "settings-preference-row pt-4"
        }
      >
        <label htmlFor="startup-page">{t("workshop.startup")}</label>
        <select
          id="startup-page"
          value={page}
          className="h-9 rounded-md border border-input bg-card px-3 text-field focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onChange={(event) => save(event.target.value === "/home" ? "/home" : "/")}
        >
          <option value="/home">{t("workshop.home")}</option>
          <option value="/">{t("Library")}</option>
        </select>
      </div>
      {requested && matches && (
        <ConfirmModal
          open
          variant="default"
          title={t("workshop.startup")}
          description={t("workshop.confirmStartup", {
            page: requested === "/home" ? t("workshop.home") : t("Library"),
          })}
          confirmLabel={t("Apply")}
          onClose={dismiss}
          onConfirm={() => {
            if (save(requested)) dismiss();
          }}
        >
          {failed && <p role="alert">{t("workshop.startupUnavailable")}</p>}
        </ConfirmModal>
      )}
      {requested && !matches && <p role="alert">{t("workshop.startupAccount")}</p>}
      {failed && !requested && (
        <p role="alert" className="text-sm text-destructive">
          {t("workshop.startupUnavailable")}
        </p>
      )}
    </>
  );
  return layout === "setup" ? (
    field
  ) : (
    <SettingsCard title={t("workshop.startup")} description={t("workshop.startupDescription")}>
      {field}
    </SettingsCard>
  );
}
