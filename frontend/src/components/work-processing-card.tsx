import { RefreshCw } from "lucide-react";
import { SettingsCard, SettingsSwitch } from "@/components/settings-card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { WorkDerivativePolicy } from "@/lib/api/work";
import { uiText } from "@/lib/locale";
import type { WorkDefinition } from "@/types";

type ProcessingSetting = keyof WorkDerivativePolicy;

/** The producers behind each switch: seven kinds of 3D file work share one setting. */
const PROCESSING: readonly {
  setting: ProcessingSetting;
  definition: WorkDefinition["name"];
  title: () => string;
  detail: () => string;
}[] = [
  {
    setting: "derivatives_mesh_enabled",
    definition: "derivatives.mesh",
    title: () => uiText("3D files"),
    detail: () =>
      uiText("Dimensions, images, plates and the 3D view of STL, 3MF, STEP and similar files."),
  },
  {
    setting: "derivatives_gcode_enabled",
    definition: "derivatives.gcode",
    title: () => uiText("Sliced files"),
    detail: () => uiText("Print time, filament and the picture saved inside each G-code file."),
  },
  {
    setting: "derivatives_toolpath_enabled",
    definition: "derivatives.toolpath",
    title: () => uiText("Print path of binary G-code"),
    detail: () => uiText("Lets the viewer draw how a .bgcode file will print."),
  },
  {
    setting: "derivatives_previews_enabled",
    definition: "derivatives.previews",
    title: () => uiText("Extra angles on Model cards"),
    detail: () => uiText("More images of each Model, so its card can show it from several sides."),
  },
];

/** What PrintStash prepares for the files in the library, one switch per setting. */
export function WorkProcessingCard({
  definitions,
  saving,
  onSave,
  onRefresh,
}: {
  definitions: readonly WorkDefinition[];
  saving: boolean;
  onSave: (policy: WorkDerivativePolicy) => void;
  onRefresh: () => void;
}) {
  const rows = PROCESSING.flatMap((row) => {
    const policy = definitions.find((definition) => definition.name === row.definition);
    return policy ? [{ ...row, policy }] : [];
  });
  const setAll = (enabled: boolean) =>
    onSave(Object.fromEntries(rows.map(({ setting }) => [setting, enabled])));

  return (
    <SettingsCard
      title={uiText("What PrintStash prepares for your files")}
      description={uiText(
        "Turning one off keeps what is already made. When you turn it on again, PrintStash catches up on the files it missed.",
      )}
      action={
        <>
          <Button size="sm" variant="outline" disabled={saving} onClick={() => setAll(true)}>
            {uiText("Turn all on")}
          </Button>
          <Button size="sm" variant="outline" disabled={saving} onClick={() => setAll(false)}>
            {uiText("Turn all off")}
          </Button>
          <Button size="sm" variant="ghost" onClick={onRefresh}>
            <RefreshCw className="h-4 w-4" aria-hidden />
            {uiText("Refresh")}
          </Button>
        </>
      }
    >
      <ul>
        {rows.map(({ setting, title, detail, policy }) => (
          <li key={setting} className="settings-list-row">
            <div className="min-w-0">
              <span className="settings-list-title">{title()}</span>
              <span id={`${setting}-detail`} className="settings-list-meta block">
                {detail()}
              </span>
            </div>
            <div>
              {policy.overridden && policy.enabled !== policy.default_enabled && (
                <Badge variant="secondary">{uiText("Changed from the default")}</Badge>
              )}
              {policy.overridden && (
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={saving}
                  onClick={() => onSave({ [setting]: null })}
                >
                  {uiText("Use the server's default")}
                </Button>
              )}
              <SettingsSwitch
                checked={policy.enabled}
                disabled={saving}
                onChange={(next) => onSave({ [setting]: next })}
                label={title()}
                descriptionId={`${setting}-detail`}
              />
            </div>
          </li>
        ))}
      </ul>
    </SettingsCard>
  );
}
