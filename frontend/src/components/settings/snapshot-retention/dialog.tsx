import { useId } from "react";
import { PlanReview } from "@/components/settings/snapshot-retention/plan-review";
import { PolicyForm } from "@/components/settings/snapshot-retention/policy-form";
import type { RetentionText } from "@/components/settings/snapshot-retention/text";
import type { Retention } from "@/components/settings/snapshot-retention/use-retention";
import { SettingsStatus } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";

export function RetentionDialog({
  name,
  retention,
  text,
}: {
  name: string;
  retention: Retention;
  text: RetentionText;
}) {
  const formId = useId();
  const { pending, plan } = retention;
  const cleaning = pending === "forget" || pending === "prune" ? pending : null;

  function body() {
    if (cleaning !== null)
      return (
        <div className="grid min-h-40 content-center justify-items-center gap-2 text-center">
          <span role="status">
            <SettingsStatus tone="waiting">{text(`working.${cleaning}`)}</SettingsStatus>
          </span>
          <p className="text-sm text-muted-foreground">{text("working.detail")}</p>
        </div>
      );
    if (plan !== null)
      return <PlanReview name={name} plan={plan} retention={retention} text={text} />;
    return <PolicyForm formId={formId} retention={retention} text={text} />;
  }

  return (
    <Modal
      open={retention.open}
      onClose={retention.close}
      title={text("title", { name })}
      className="settings-dialog sm:max-w-180"
      footer={
        <>
          {cleaning === null && plan !== null && (
            <Button variant="ghost" className="mr-auto" onClick={retention.startOver}>
              {uiText("Back")}
            </Button>
          )}
          <Button variant="outline" onClick={retention.close}>
            {uiText("Close")}
          </Button>
          {cleaning === null && plan === null && (
            <Button type="submit" form={formId} loading={pending === "preview"}>
              {uiText("Create preview")}
            </Button>
          )}
        </>
      }
    >
      {body()}
    </Modal>
  );
}
