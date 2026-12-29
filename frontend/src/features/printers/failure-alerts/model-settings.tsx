import { SettingsNotice } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import type { FailureModel, FailureModelInstallation } from "@/lib/api/failure-alerts";
import { userMessage } from "@/lib/errors";
import { formatBytes } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { ModelLicence } from "./model-licence";
import { useFailureModelCommands } from "./queries";
import type { FailureModelText } from "./text";

/** The model PrintStash can run itself: offer it, follow its download, or say why it failed. */
export function FailureModelSettings({
  model: { installation, size_bytes, source_url },
  text,
  installed,
  replacesServer,
  onRemove,
}: {
  model: FailureModel;
  text: FailureModelText;
  installed: boolean;
  replacesServer: boolean;
  onRemove: () => void;
}) {
  const { t } = useI18n();
  const { install, cancel } = useFailureModelCommands();
  const error = install.error ?? cancel.error;
  const installing = installation?.state === "installing";
  return (
    <section aria-label={text("name")} className="space-y-3 py-4">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0 flex-1 basis-60 space-y-1 text-sm text-muted-foreground">
          <p className="font-medium text-foreground">{text("name")}</p>
          <p>{installed ? text("installed") : text("help", { size: formatBytes(size_bytes) })}</p>
          <p>{text(installed ? "watching" : "automatic")}</p>
          {replacesServer && !installing && <p>{text("replacesServer")}</p>}
        </div>
        {installed ? (
          <Button size="sm" variant="danger" onClick={onRemove}>
            {t("Remove")}
          </Button>
        ) : (
          !installing && (
            <Button size="sm" loading={install.isPending} onClick={() => install.mutate()}>
              {text(installation ? "tryAgain" : "install")}
            </Button>
          )
        )}
      </div>
      {installation?.state === "installing" && (
        <Download
          installation={installation}
          text={text}
          cancelling={cancel.isPending}
          onCancel={() => cancel.mutate(installation.job_id)}
        />
      )}
      {installation?.state === "failed" && !install.isPending && (
        <SettingsNotice role="alert" tone="danger" title={text("installFailed")}>
          <p>{text(`failed.${installation.problem}`)}</p>
        </SettingsNotice>
      )}
      {error && <SettingsNotice role="alert" tone="danger" title={userMessage(error)} />}
      <ModelLicence text={text} source={source_url} />
    </section>
  );
}

function Download({
  installation: { progress },
  text,
  cancelling,
  onCancel,
}: {
  installation: Extract<FailureModelInstallation, { state: "installing" }>;
  text: FailureModelText;
  cancelling: boolean;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const percent = Math.round(progress * 100);
  return (
    <div className="flex items-center gap-4">
      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex items-baseline justify-between gap-4 text-sm">
          <p role="status">{text("installing")}</p>
          <span className="font-mono text-xs tabular-nums text-muted-foreground">{percent}%</span>
        </div>
        <div
          role="progressbar"
          aria-label={text("installing")}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          className="h-1.5 overflow-hidden rounded-full bg-muted"
        >
          <div
            className="h-full origin-left bg-primary"
            style={{ transform: `scaleX(${progress})` }}
          />
        </div>
      </div>
      <Button size="sm" variant="outline" loading={cancelling} onClick={onCancel}>
        {t("Cancel")}
      </Button>
    </div>
  );
}
