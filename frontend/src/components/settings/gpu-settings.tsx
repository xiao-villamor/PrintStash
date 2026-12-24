import { useQuery } from "@tanstack/react-query";
import { GpuServerStatus } from "@/components/gpu-server-status";
import { SettingsCard, SettingsChoiceCards, SettingsScope } from "@/components/settings-card";
import { selectedOption } from "@/components/settings/settings-format";
import type { ViewerPreferences } from "@/components/settings/use-viewer-preferences";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { MeshRendererPreference } from "@/lib/preview-preferences";
import { settingsComputeOptions } from "@/lib/queries/settings-system";

const MESH_RENDERERS = [
  "webgl",
  "auto",
  "webgpu",
] as const satisfies readonly MeshRendererPreference[];

/** The GPU the server can use, and the renderer this browser uses. */
export function GpuSettings({ active, viewer }: { active: boolean; viewer: ViewerPreferences }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const computeRead = useQuery({
    ...settingsComputeOptions(),
    enabled: !!user?.is_superuser && active,
  });
  if (!active) return null;
  return (
    <div className="settings-grouped">
      {user?.is_superuser && (
        <SettingsCard
          title={t("gpu.server.title")}
          description={t("gpu.server.description")}
          action={
            <Button
              variant="outline"
              size="sm"
              loading={computeRead.isFetching && !computeRead.isPending}
              onClick={() => void computeRead.refetch()}
            >
              {t("gpu.server.refresh")}
            </Button>
          }
        >
          <GpuServerStatus read={computeRead} />
        </SettingsCard>
      )}
      <SettingsCard
        title={uiText("3D rendering")}
        description={uiText(
          "How this browser draws 3D models. If models look wrong or do not appear, use the first option.",
        )}
        action={<SettingsScope scope="browser" />}
      >
        <SettingsChoiceCards
          label={uiText("Mesh renderer")}
          value={viewer.values.meshRenderer}
          onChange={(value) =>
            viewer.save({
              meshRenderer: selectedOption(MESH_RENDERERS, value),
            })
          }
          options={[
            {
              value: "webgl",
              label: uiText("Most compatible (WebGL)"),
              detail: uiText("Works on every supported browser."),
            },
            {
              value: "auto",
              label: uiText("Automatic · experimental"),
              detail: uiText(
                "Uses the newer WebGPU when this device has it, and WebGL otherwise. Needs HTTPS or localhost.",
              ),
            },
            {
              value: "webgpu",
              label: uiText("WebGPU · experimental"),
              detail: uiText(
                "Fastest on recent graphics cards. Uses WebGL if this device lacks it.",
              ),
            },
          ]}
        />
      </SettingsCard>
    </div>
  );
}
