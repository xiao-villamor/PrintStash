import { useId } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import { COLLECTION_NAME_LIMIT, type CollectionCreation } from "./use-collection-creation";

export function NewCollectionDialog({
  form,
  canType,
  canSubmit,
  denied,
}: {
  form: CollectionCreation["form"];
  canType: boolean;
  canSubmit: boolean;
  denied: boolean;
}) {
  const formId = useId();
  const nameId = useId();
  return (
    <Modal
      open={form.open}
      onClose={form.close}
      title={uiText("New collection")}
      description={uiText("Create a collection inside the current collection.")}
      className="max-w-[480px]"
      footer={
        <>
          <Button type="button" variant="outline" onClick={form.cancel}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={formId} disabled={!canType || !canSubmit}>
            {uiText("Create collection")}
          </Button>
        </>
      }
    >
      <form
        id={formId}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void form.submit();
        }}
      >
        {denied && (
          <p className="mb-4 text-sm text-muted-foreground">
            {uiText("Admin access required for this collection")}
          </p>
        )}
        <FormField
          label={uiText("Name")}
          htmlFor={nameId}
          error={form.nameError}
          errorId={`${nameId}-error`}
        >
          <Input
            id={nameId}
            data-autofocus
            value={form.name}
            aria-invalid={form.nameError ? true : undefined}
            aria-describedby={form.nameError ? `${nameId}-error` : undefined}
            onChange={(event) => form.rename(event.target.value)}
            disabled={!canType}
            maxLength={COLLECTION_NAME_LIMIT}
          />
        </FormField>
      </form>
    </Modal>
  );
}
