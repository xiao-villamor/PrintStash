import { useState } from "react";
import { Button } from "@/components/ui/button";
import { parseApiError, userMessage } from "@/lib/errors";
import type { FieldDefinition } from "@/types/inventory";
import { useFieldWrite, useInventory } from "./queries";
import { FieldType } from "./specification-fields";
import { SpoolForm, TextField } from "./spool-form";
import { useInventoryText } from "./text";

export function FieldDefinitionsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const text = useInventoryText();
  const fields = useInventory(false).data?.field_definitions;
  const write = useFieldWrite();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<FieldDefinition["kind"]>("text");
  const message = write.error
    ? parseApiError(write.error).status === 409
      ? text("repeated")
      : userMessage(write.error)
    : null;
  return (
    <SpoolForm
      open={open}
      title={text("fieldDefinitions")}
      onClose={onClose}
      saving={write.isPending}
      problem={message ? { kind: "refused", message } : null}
      useLatestLabel={text("loadLatest")}
      onUseLatest={onClose}
      onSubmit={() => write.mutate({ name: name.trim(), kind }, { onSuccess: onClose })}
    >
      <p className="text-sm text-muted-foreground">{text("definitionHelp")}</p>
      {fields?.length ? (
        <ul className="divide-y">
          {fields.map((row) => (
            <li className="flex items-center justify-between gap-3 py-2 text-sm" key={row.id}>
              <span className="min-w-0 break-words">
                {row.name} · {text(row.kind)}
              </span>
              <Button
                type="button"
                size="xs"
                variant="ghost"
                disabled={write.isPending}
                aria-label={text("remove") + " " + row.name}
                onClick={() => write.mutate({ id: row.id })}
              >
                {text("remove")}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      <div className="grid gap-4 sm:grid-cols-2">
        <TextField label={text("field")} maxLength={200} value={name} onChange={setName} />
        <FieldType kind={kind} onChange={setKind} />
      </div>
    </SpoolForm>
  );
}
