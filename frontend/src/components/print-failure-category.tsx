import { useState } from "react";
import { Pencil } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { OptionPicker } from "@/components/ui/option-picker";
import { updatePrintFailureCategory } from "@/lib/api";
import { FAILURE_CATEGORY_LABELS, isFailureCategory } from "@/lib/failure-categories";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { FailureCategory } from "@/types";

const categoryLabels = FAILURE_CATEGORY_LABELS;

const categories = Object.keys(categoryLabels).filter(isFailureCategory);

const categoryOptions = () =>
  categories.map((category) => ({ value: category, label: uiText(categoryLabels[category]) }));

export function PrintFailureCategoryField({
  value,
  onChange,
  disabled,
}: {
  value: FailureCategory;
  onChange: (value: FailureCategory) => void;
  disabled: boolean;
}) {
  return (
    <OptionPicker
      label={uiText("Failure category")}
      options={categoryOptions()}
      value={value}
      onChange={onChange}
      disabled={disabled}
    />
  );
}

/** The same causes where naming one is optional. */
export function OptionalFailureCategoryField({
  value,
  onChange,
  disabled,
}: {
  value: FailureCategory | null;
  onChange: (value: FailureCategory | null) => void;
  disabled: boolean;
}) {
  return (
    <OptionPicker
      label={uiText("What went wrong? (optional)")}
      options={categoryOptions()}
      value={value}
      onChange={onChange}
      disabled={disabled}
      other={{
        label: uiText("Not specified"),
        selected: value === null,
        onSelect: () => onChange(null),
      }}
    />
  );
}

export function PrintFailureCategoryControl({
  jobId,
  category,
  onSaved,
}: {
  jobId: number;
  category: FailureCategory;
  onSaved: () => void;
}) {
  const [draft, setDraft] = useState<FailureCategory | null>(null);
  const [saving, setSaving] = useState(false);

  async function save() {
    if (draft === null || draft === category || saving) return;
    setSaving(true);
    try {
      await updatePrintFailureCategory(jobId, draft);
      onSaved();
      setDraft(null);
    } catch (error) {
      toast.error(error);
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <Button
        className="self-start"
        size="xs"
        variant="outline"
        aria-label={uiText("Edit failure category: {category}", {
          category: uiText(categoryLabels[category]),
        })}
        onClick={() => setDraft(category)}
      >
        {uiText(categoryLabels[category])}
        <Pencil aria-hidden className="size-3" />
      </Button>
      <Modal
        open={draft !== null}
        onClose={() => {
          if (!saving) setDraft(null);
        }}
        title={uiText("Edit failure category")}
        dismissible={!saving}
        footer={
          <>
            <Button size="sm" variant="outline" disabled={saving} onClick={() => setDraft(null)}>
              {uiText("Cancel")}
            </Button>
            <Button size="sm" disabled={draft === category} loading={saving} onClick={save}>
              {uiText("Save")}
            </Button>
          </>
        }
      >
        {draft !== null && (
          <PrintFailureCategoryField value={draft} onChange={setDraft} disabled={saving} />
        )}
      </Modal>
    </>
  );
}
