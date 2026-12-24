import { Check, Copy, ExternalLink, Link2 } from "lucide-react";
import type { ReactNode } from "react";
import { SettingsCard } from "@/components/settings-card";
import type { ApiKeyIssuing } from "@/components/settings/use-api-key-issuing";
import { WaitingStatus } from "@/components/settings/waiting-status";
import { Button } from "@/components/ui/button";
import { CHROME_EXTENSION_URL } from "@/lib/browser-extension-setup";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

function Step({
  number,
  state,
  title,
  detail,
  children,
}: {
  number: number;
  state: "now" | "done" | "later";
  title: string;
  detail: string;
  children?: ReactNode;
}) {
  return (
    <li className="settings-step" data-state={state}>
      <span aria-hidden className="settings-step-marker">
        {state === "done" ? <Check className="size-3.5" /> : number}
      </span>
      <div className="min-w-0">
        <p className="text-sm font-medium">{title}</p>
        <p className="text-field text-muted-foreground">{detail}</p>
      </div>
      {children && <div className="settings-step-action">{children}</div>}
    </li>
  );
}

/** The one-click connection could not be left for the extension: show its key instead. */
function ManualKey({ secret, apiKeys }: { secret: string; apiKeys: ApiKeyIssuing }) {
  return (
    <>
      <code className="min-w-0 rounded-md border border-border bg-background px-3 py-1.5 text-field break-all">
        {secret}
      </code>
      <Button
        variant="outline"
        size="sm"
        aria-label={uiText("Copy API key")}
        onClick={() => void apiKeys.copySecret()}
      >
        <Copy className="size-3.5" aria-hidden />
        {uiText("Copy")}
      </Button>
      <Button variant="ghost" size="sm" onClick={apiKeys.dismissReceipt}>
        {uiText("Done")}
      </Button>
    </>
  );
}

/** Three steps from no extension to the first saved Model. */
export function ExtensionSetupCard({
  apiKeys,
  onUseCode,
}: {
  apiKeys: ApiKeyIssuing;
  onUseCode: () => void;
}) {
  useUiLocale();
  const receipt = apiKeys.receipt?.extension ? apiKeys.receipt : null;
  const handoff = receipt?.handoff ?? null;
  const otherKey = apiKeys.receipt !== null && receipt === null;
  return (
    <SettingsCard
      title={uiText("Set it up")}
      action={
        <Button variant="ghost" size="sm" onClick={onUseCode}>
          <Link2 className="size-4" aria-hidden />
          {uiText("Use a pairing code")}
        </Button>
      }
    >
      <ol className="settings-list">
        <Step
          number={1}
          state={receipt ? "done" : "now"}
          title={uiText("Add the extension")}
          detail={
            receipt
              ? uiText("Not there yet? Get it from the Chrome Web Store.")
              : uiText("For Chrome and Edge.")
          }
        >
          <Button asChild size="sm" variant={receipt ? "outline" : "default"}>
            <a href={CHROME_EXTENSION_URL} target="_blank" rel="noopener noreferrer">
              {receipt ? uiText("Get the extension") : uiText("Add to Chrome")}
              {receipt && <ExternalLink className="size-3.5 text-muted-foreground" aria-hidden />}
            </a>
          </Button>
        </Step>
        {receipt && !handoff ? (
          <Step
            number={2}
            state="now"
            title={uiText("Enter this key in the extension")}
            detail={uiText(
              "PrintStash could not hand the connection over in this tab. Choose API key in the extension and paste it. It is shown once.",
            )}
          >
            <ManualKey secret={receipt.secret} apiKeys={apiKeys} />
          </Step>
        ) : handoff ? (
          <Step
            number={2}
            state="now"
            title={uiText("Open the extension in this tab")}
            detail={uiText(
              "Click the PrintStash icon in your browser toolbar to finish. This connection works once and only here.",
            )}
          >
            <WaitingStatus expiresAt={handoff.expiresAt}>
              {uiText("Waiting for the extension")}
            </WaitingStatus>
            <Button variant="outline" size="sm" onClick={() => void apiKeys.cancelExtension()}>
              {uiText("Cancel")}
            </Button>
          </Step>
        ) : (
          <Step
            number={2}
            state="now"
            title={uiText("Connect this browser")}
            detail={
              otherKey
                ? uiText("Close the new key in API & assistants before you connect a browser.")
                : uiText(
                    "PrintStash prepares a one-time connection. Then open the extension in this tab to finish.",
                  )
            }
          >
            <Button
              variant="outline"
              size="sm"
              loading={apiKeys.busy}
              disabled={otherKey || apiKeys.query.isError || apiKeys.query.isPending}
              onClick={() => void apiKeys.issue({ extension: true })}
            >
              {uiText("Connect this browser")}
            </Button>
          </Step>
        )}
        <Step
          number={3}
          state={receipt ? "later" : "now"}
          title={uiText("Save your first Model")}
          detail={uiText("Open a Model page on a supported site and click the PrintStash icon.")}
        />
      </ol>
    </SettingsCard>
  );
}
