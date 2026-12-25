import { ExternalLink } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import type { McpAccessRead } from "@/lib/api/mcp-access";
import { userMessage } from "@/lib/errors";
import { useFormValidation } from "@/lib/form-validation";
import { uiText } from "@/lib/locale";
import { MCP_GUIDE } from "@/lib/mcp-setup";
import { useMcpAccess } from "@/lib/queries/settings-mcp";

const EXAMPLE_ADDRESS = "https://printstash.example.com";

function suggestedAddress(saved: string | null): string {
  if (saved) return saved.replace(/\/mcp$/, "");
  return window.location.protocol === "https:" ? window.location.origin : "";
}

/** Asks for the address assistants reach PrintStash at, and turns them on with it. */
export function McpAddressDialog({
  access,
  onClose,
}: {
  access: McpAccessRead;
  onClose: () => void;
}) {
  const { mutation } = useMcpAccess(false);
  const validation = useFormValidation();
  const [address, setAddress] = useState(() => suggestedAddress(access.address));
  const busy = mutation.isPending;
  const insecure = !access.address && window.location.protocol !== "https:";

  return (
    <Modal
      open
      onClose={() => {
        if (!busy) onClose();
      }}
      title={
        access.enabled
          ? uiText("Change the address for assistants")
          : uiText("Let assistants connect")
      }
      className="settings-dialog sm:max-w-130"
      footer={
        <>
          <Button variant="outline" onClick={onClose} disabled={busy}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form="mcp-address-form" loading={busy}>
            {access.enabled ? uiText("Save address") : uiText("Turn on")}
          </Button>
        </>
      }
    >
      <form
        id="mcp-address-form"
        className="grid gap-4"
        {...validation.formProps}
        onSubmit={(event) =>
          validation.handle(event, () => {
            event.preventDefault();
            mutation.mutate(
              { choice: { enabled: true, address }, base: access },
              { onSuccess: onClose },
            );
          })
        }
      >
        <p className="text-sm text-muted-foreground">
          {access.enabled
            ? uiText("Assistants that are already connected have to connect again.")
            : uiText(
                "Anyone with an account here can connect an assistant. They sign in and approve what it may do, and it never gets more access than they have.",
              )}
        </p>
        <FieldErrors errors={validation.errors}>
          <FormField
            htmlFor="mcp-address"
            label={uiText("PrintStash address")}
            hint={uiText("The https:// address you open PrintStash with.")}
            hintId="mcp-address-hint"
          >
            <Input
              id="mcp-address"
              type="url"
              value={address}
              onChange={(event) => setAddress(event.target.value)}
              placeholder={EXAMPLE_ADDRESS}
              maxLength={500}
              autoComplete="off"
              aria-describedby="mcp-address-hint"
              required
            />
          </FormField>
        </FieldErrors>
        {insecure && (
          <p className="text-sm text-muted-foreground">
            {uiText(
              "You opened PrintStash without HTTPS, and assistants need it. Set up an HTTPS address first.",
            )}{" "}
            <a
              href={MCP_GUIDE}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-foreground underline underline-offset-2"
            >
              {uiText("Setup guide")}
              <ExternalLink className="size-3.5" aria-hidden />
            </a>
          </p>
        )}
        {mutation.isError && (
          <p role="alert" className="text-sm text-destructive">
            {userMessage(mutation.error)}
          </p>
        )}
      </form>
    </Modal>
  );
}
