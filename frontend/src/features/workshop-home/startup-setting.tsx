import { useState } from "react";
import { SettingsCard } from "@/components/settings-card";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { readStartupPage, setStartupPage } from "./entry";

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
          onChange={(event) => {
            const next = event.target.value === "/home" ? "/home" : "/";
            const saved = setStartupPage(userId, next);
            setFailed(!saved);
            if (saved) setPage(next);
          }}
        >
          <option value="/home">{t("workshop.home")}</option>
          <option value="/">{t("Library")}</option>
        </select>
      </div>
      {failed && (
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
