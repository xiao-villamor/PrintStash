import { SettingsStatus } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";

/** The one place that saves a page of settings, shown only while something differs. */
export function SettingsSaveBar({
  children,
  saving,
  disabled,
  onDiscard,
  onSave,
}: {
  /** Says what changed, by the name of its group. */
  children: string;
  saving: boolean;
  disabled: boolean;
  onDiscard: () => void;
  onSave: () => void;
}) {
  return (
    <div role="region" aria-label={uiText("Unsaved changes")} className="settings-save-bar">
      <SettingsStatus tone="warning">{children}</SettingsStatus>
      <div className="flex max-w-full flex-wrap gap-2">
        <Button variant="ghost" size="sm" disabled={saving} onClick={onDiscard}>
          {uiText("Discard")}
        </Button>
        <Button size="sm" loading={saving} disabled={disabled} onClick={onSave}>
          {uiText("Save changes")}
        </Button>
      </div>
    </div>
  );
}
