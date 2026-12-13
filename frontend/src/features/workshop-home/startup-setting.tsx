import { useState } from "react";
import { SettingsCard } from "@/components/settings-card";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { readStartupPage, setStartupPage } from "./entry";

export function StartupSetting() {
  const { user, verified } = useAuth();
  return user && verified === true ? <StartupField key={user.id} userId={user.id} /> : null;
}

function StartupField({ userId }: { userId: number }) {
  const { t } = useI18n();
  const [page, setPage] = useState(() => readStartupPage(userId));
  const [failed, setFailed] = useState(false);
  return (
    <SettingsCard title={t("workshop.startup")} description={t("workshop.startupDescription")}>
      <div className="settings-preference-row pt-4">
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
          <option value="/">{t("Library")}</option>
          <option value="/home">{t("workshop.home")}</option>
        </select>
      </div>
      {failed && (
        <p role="alert" className="text-sm text-destructive">
          {t("workshop.startupUnavailable")}
        </p>
      )}
    </SettingsCard>
  );
}
