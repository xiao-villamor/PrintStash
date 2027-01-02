import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { captureEditingBase } from "@/lib/api/editing";
import { userMessage } from "@/lib/errors";
import { useProfileCommands } from "@/lib/queries/profiles";
import { getSessionVersion } from "@/lib/session-transport";
import type { FilamentProfileRead } from "@/types/models";
import { useInventory } from "./queries";
import { CustomFieldEditor } from "./specification-fields";
import { draftFields, serializeFields } from "./specifications";
import { SpoolForm } from "./spool-form";
import { InventoryTextContext, useInventoryText, useLoadedInventoryText } from "./text";

export function FilamentProperties({
  profile,
  disabled,
}: {
  profile: FilamentProfileRead;
  disabled: boolean;
}) {
  const text = useLoadedInventoryText();
  const [base, setBase] = useState<FilamentProfileRead | null>(null);
  if (!text) return null;
  return (
    <InventoryTextContext value={text}>
      <Button type="button" variant="outline" disabled={disabled} onClick={() => setBase(profile)}>
        {text("filamentProperties")}
      </Button>
      {base && <PropertyEditor profile={base} onClose={() => setBase(null)} />}
    </InventoryTextContext>
  );
}

function PropertyEditor({
  profile,
  onClose,
}: {
  profile: FilamentProfileRead;
  onClose: () => void;
}) {
  const id = useId();
  const text = useInventoryText();
  const { updateFilament } = useProfileCommands();
  useInventory();
  const [fields, setFields] = useState(() => draftFields(profile.custom_fields));
  const [diameter, setDiameter] = useState(String(profile.diameter_mm ?? ""));
  const [density, setDensity] = useState(String(profile.density_g_cm3 ?? ""));
  return (
    <SpoolForm
      open
      title={text("filamentProperties")}
      onClose={onClose}
      saving={updateFilament.isPending}
      problem={
        updateFilament.error
          ? { kind: "refused", message: userMessage(updateFilament.error) }
          : null
      }
      useLatestLabel={text("loadLatest")}
      onUseLatest={onClose}
      onSubmit={() =>
        updateFilament.mutate(
          {
            id: profile.id,
            base: captureEditingBase(profile),
            session: getSessionVersion(),
            payload: {
              diameter_mm: diameter ? Number(diameter) : null,
              density_g_cm3: density ? Number(density) : null,
              custom_fields: fields.length ? serializeFields(fields) : null,
            },
          },
          { onSuccess: onClose },
        )
      }
    >
      <p className="text-sm text-muted-foreground">{text("sharedProfileFields")}</p>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label={text("diameter")} htmlFor={id + "diameter"} optional>
          <Input
            id={id + "diameter"}
            type="number"
            step="any"
            min={0.1}
            max={10}
            value={diameter}
            onChange={(event) => setDiameter(event.target.value)}
          />
        </FormField>
        <FormField label={text("density")} htmlFor={id + "density"} optional>
          <Input
            id={id + "density"}
            type="number"
            step="any"
            min={0.01}
            max={30}
            value={density}
            onChange={(event) => setDensity(event.target.value)}
          />
        </FormField>
        <CustomFieldEditor extra={fields} onChange={setFields} />
      </div>
    </SpoolForm>
  );
}
