import { useId, useState } from "react";
import { Check, Copy } from "lucide-react";

import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { uiText } from "@/lib/locale";
import { copyReached } from "@/lib/share-link";
import { toast } from "@/lib/toast";

/** One permission of a link: its name, an optional line about it, and On or Off. */
export function ShareLinkSwitch({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const hintId = useId();
  return (
    <div className="flex items-center justify-between gap-4">
      <div className="min-w-0">
        <span className="text-field font-medium text-foreground">{label}</span>
        {hint && (
          <p id={hintId} className="mt-0.5 text-xs text-muted-foreground">
            {hint}
          </p>
        )}
      </div>
      <Switch
        checked={checked}
        onChange={onChange}
        label={label}
        descriptionId={hint ? hintId : undefined}
        stateLabels={{ on: uiText("On"), off: uiText("Off") }}
      />
    </div>
  );
}

export function ShareLinkAccess({
  expiresInDays,
  expiresError,
  onExpiryChange,
  allowDownload,
  onDownloadChange,
}: {
  expiresInDays: number;
  expiresError: string | null;
  onExpiryChange: (days: number) => void;
  allowDownload: boolean;
  onDownloadChange: (value: boolean) => void;
}) {
  return (
    <>
      <h3 className="text-sm font-semibold">{uiText("Link access")}</h3>
      <div className="space-y-4">
        <FormField
          label={uiText("Expires (days)")}
          htmlFor="share-expires-days"
          error={expiresError}
          errorId="share-expires-days-error"
        >
          <Input
            id="share-expires-days"
            type="number"
            min={1}
            max={365}
            value={expiresInDays}
            onChange={(e) => onExpiryChange(Number(e.target.value))}
            aria-invalid={expiresError ? true : undefined}
            aria-describedby={expiresError ? "share-expires-days-error" : undefined}
            className="w-40"
          />
        </FormField>
        <ShareLinkSwitch
          label={uiText("Allow file download")}
          checked={allowDownload}
          onChange={onDownloadChange}
        />
      </div>
    </>
  );
}

export function NewShareLink({
  url,
  label = uiText("New link (copy it now)"),
  current,
}: {
  url: string;
  label?: string;
  current: () => boolean;
}) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    const reached = await copyReached(url);
    if (!current()) return;
    if (!reached) {
      toast.error(uiText("Copy failed. Select the text and copy it manually."));
      return;
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="rounded-md border border-border bg-muted/30 p-3">
      <p className="font-mono text-3xs uppercase tracking-wider text-on-surface-variant mb-1">
        {label}
      </p>
      <div className="flex items-center gap-2">
        <Input readOnly value={url} aria-label={label} className="flex-1 font-mono text-2xs" />
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          aria-label={uiText("Copy link")}
          onClick={copy}
        >
          {copied ? (
            <Check className="h-4 w-4 text-success" aria-hidden />
          ) : (
            <Copy className="h-4 w-4" aria-hidden />
          )}
        </Button>
      </div>
    </div>
  );
}
