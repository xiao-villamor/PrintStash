import { useId } from "react";

import { Switch } from "@/components/ui/switch";
import { formatBytes } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type { SetupFailureModel } from "@/types/config";
import { ModelLicence } from "./model-licence";
import { useFailureModelText } from "./text";

/** The first-run offer to install the detection model. Off until the owner asks for it. */
export function SetupFailureModelChoice({
  model,
  chosen,
  onChange,
}: {
  model: SetupFailureModel;
  chosen: boolean;
  onChange: (chosen: boolean) => void;
}) {
  const { t } = useI18n();
  const text = useFailureModelText();
  const descriptionId = useId();
  if (!text) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {t("Loading…")}
      </p>
    );
  }
  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 text-sm">
          <p className="font-medium text-foreground">{text("setup.switch")}</p>
          <div id={descriptionId} className="mt-0.5 space-y-2 text-muted-foreground">
            <p>{text("help", { size: formatBytes(model.size_bytes) })}</p>
            <p>{text("automatic")}</p>
          </div>
        </div>
        <Switch
          checked={chosen}
          onChange={onChange}
          label={text("setup.switch")}
          descriptionId={descriptionId}
          stateLabels={{ on: t("On"), off: t("Off") }}
        />
      </div>
      <ModelLicence text={text} source={model.source_url} />
    </div>
  );
}
