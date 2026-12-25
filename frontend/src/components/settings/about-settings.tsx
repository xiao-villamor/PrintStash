import { CircleArrowUp, Loader2 } from "lucide-react";
import { SettingsCard } from "@/components/settings-card";
import { SETTINGS_BUTTON as BTN_SECONDARY } from "@/components/settings-controls";
import type { SystemStatus } from "@/components/settings/use-system-status";
import { useAuth } from "@/lib/auth-context";
import { CHANGELOG, GITHUB_REPO, GITHUB_REPO_LABEL } from "@/lib/changelog";
import { useUiLocale } from "@/lib/i18n";
import { knownUiText, uiText } from "@/lib/locale";

export function AboutSettings({ system }: { system: SystemStatus }) {
  useUiLocale();
  const { user } = useAuth();
  const { health, releaseStatus, releaseChecking, checkForUpdates } = system;
  const latestRelease = CHANGELOG[0];
  return (
    <div className="settings-grouped">
      <SettingsCard
        title={uiText("Version")}
        description={uiText("A self-hosted 3D printing workspace, from model library to printer.")}
        action={
          <div className="flex flex-wrap gap-2">
            <a
              href={`https://github.com/${GITHUB_REPO}`}
              target="_blank"
              rel="noreferrer noopener"
              className={BTN_SECONDARY}
            >
              GitHub
            </a>
            <button
              type="button"
              onClick={() => void checkForUpdates(true)}
              disabled={!user?.is_superuser || releaseChecking}
              className={BTN_SECONDARY}
            >
              {releaseChecking && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              {releaseChecking ? uiText("Checking") : uiText("Check for updates")}
            </button>
          </div>
        }
      >
        <div className="pb-2">
          {releaseStatus?.status === "update_available" && releaseStatus.latest_version && (
            <div
              role="status"
              className="my-2 flex flex-wrap items-center justify-between gap-3 rounded-md border border-border p-3"
            >
              <div className="flex min-w-0 items-start gap-2">
                <CircleArrowUp className="mt-0.5 h-4 w-4 shrink-0 text-foreground" aria-hidden />
                <div>
                  <p className="text-field font-semibold text-foreground">
                    {uiText("Update available: v")}
                    {releaseStatus.latest_version}
                  </p>
                  <p className="settings-row-hint">
                    {uiText(
                      "This vault is running v{value1}. Review release notes before updating your self-hosted installation.",
                      { value1: String(releaseStatus.current_version ?? "") },
                    )}
                  </p>
                </div>
              </div>
              <a
                href={
                  releaseStatus.release_url ?? `https://github.com/${GITHUB_REPO}/releases/latest`
                }
                target="_blank"
                rel="noreferrer noopener"
                className={BTN_SECONDARY}
              >
                {uiText("View release")}
              </a>
            </div>
          )}
          <div className="settings-readonly-row">
            <div>
              <p className="text-field font-medium text-foreground">{uiText("Installed")}</p>
              <p className="settings-row-hint">
                {releaseStatus?.status === "up_to_date"
                  ? uiText("Latest published release installed.")
                  : releaseStatus?.status === "unavailable"
                    ? uiText("Release check unavailable. Try again later.")
                    : uiText("API server status and version")}
              </p>
            </div>
            <span className="font-mono text-field text-foreground">
              {health?.version
                ? uiText("v{value1}", { value1: health.version })
                : uiText("Loading…")}
            </span>
          </div>
          <div className="settings-readonly-row">
            <p className="text-field font-medium text-foreground">{uiText("Source")}</p>
            <span className="font-mono text-field text-foreground">{GITHUB_REPO_LABEL}</span>
          </div>
        </div>
      </SettingsCard>

      <SettingsCard
        title={uiText("Latest changes")}
        description={uiText("What changed in the current release")}
      >
        {latestRelease && (
          <div className="max-w-[80ch] py-4">
            <p className="text-sm font-semibold text-foreground">
              {uiText("v{value1}", { value1: String(latestRelease.version ?? "") })}
              <span className="font-normal text-muted-foreground">
                {" · "}
                {knownUiText(latestRelease.date)}
              </span>
            </p>
            <ul className="mt-2 list-disc space-y-1.5 pl-5 text-field text-foreground marker:text-muted-foreground">
              {latestRelease.changes.map((change, i) => (
                <li key={i}>{knownUiText(change)}</li>
              ))}
            </ul>
          </div>
        )}
      </SettingsCard>
    </div>
  );
}
