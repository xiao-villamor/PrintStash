import { useState } from "react";
import { McpAddressDialog } from "@/components/settings/mcp-address-dialog";
import { SettingsSwitch } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import { useMcpAccess } from "@/lib/queries/settings-mcp";

/** The administrator's switch: a known address turns on at once, otherwise it is asked for. */
export function McpAccessRow() {
  const { query, mutation } = useMcpAccess(true);
  const [asking, setAsking] = useState(false);
  const access = query.data;

  if (query.isError)
    return (
      <ErrorState
        layout="inline"
        className="my-4"
        title={uiText("Could not load whether assistants can connect.")}
        message={userMessage(query.error)}
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    );
  if (!access) return null;

  const saved = { onSuccess: () => void toast.success(uiText("Saved.")) };
  const change = (enabled: boolean) => {
    if (!enabled) mutation.mutate({ choice: { enabled: false }, base: access }, saved);
    else if (access.address)
      mutation.mutate({ choice: { enabled: true, address: access.address }, base: access }, saved);
    else setAsking(true);
  };

  return (
    <div className="settings-list-row">
      <div>
        <p className="text-sm font-medium">{uiText("Let assistants connect")}</p>
        <p id="mcp-access-detail" className="text-field text-muted-foreground">
          {access.enabled
            ? uiText("Turning this off disconnects every assistant until you turn it on again.")
            : uiText("No assistant can reach PrintStash while this is off.")}
        </p>
        {mutation.isError && (
          <p role="alert" className="text-field text-destructive">
            {userMessage(mutation.error)}
          </p>
        )}
      </div>
      <div>
        <SettingsSwitch
          label={uiText("Let assistants connect")}
          descriptionId="mcp-access-detail"
          checked={access.enabled}
          disabled={mutation.isPending}
          onChange={change}
        />
      </div>
      {asking && <McpAddressDialog access={access} onClose={() => setAsking(false)} />}
    </div>
  );
}

/** Opens the same address question for a vault that already lets assistants in. */
export function McpAddressButton() {
  const { query } = useMcpAccess(true);
  const [open, setOpen] = useState(false);
  if (!query.data) return null;
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        aria-label={uiText("Change the address for assistants")}
        onClick={() => setOpen(true)}
      >
        {uiText("Change")}
      </Button>
      {open && <McpAddressDialog access={query.data} onClose={() => setOpen(false)} />}
    </>
  );
}
