import { useState, type FormEvent, type RefObject } from "react";

import { usePrinterSettingsCommand } from "@/features/printers/settings-edit";
import { userMessage } from "@/lib/errors";
import { useFormValidation } from "@/lib/form-validation";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { canSchedulePrinter } from "@/lib/printer-providers";
import type { PrinterRead } from "@/types";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import {
  printerSettingsDraft,
  printerSettingsUpdate,
  unsavedPrinterSettings,
  type PrinterSettingsDraft,
} from "./printer-settings-draft";

/** A dialog that shows this form keeps its buttons and its saving state in its own footer. */
export interface PrinterSettingsModalActions {
  formId: string;
  target: HTMLElement | null;
  saveBlocked: boolean;
  saving: boolean;
  setSaving: (saving: boolean) => void;
}

/** `afterSave` saves edits held outside this form, such as the outlet, after the printer. */
export interface PrinterSettingsFormOptions {
  printer: PrinterRead;
  canEdit: boolean;
  modalActions?: PrinterSettingsModalActions;
  onSaved?: () => void;
  afterSave?: () => Promise<void>;
}

/**
 * One editing session of a printer's settings. It is based on the printer as first shown,
 * and only a confirmed save or an adopted review replaces that base. Permission to send
 * is given outside the form, so what it unlocks follows the printer without losing an edit.
 */
export function usePrinterSettingsForm(
  element: RefObject<HTMLFormElement | null>,
  {
    printer: initialPrinter,
    canEdit,
    modalActions,
    onSaved,
    afterSave,
  }: PrinterSettingsFormOptions,
) {
  const [printer, setPrinter] = useState(initialPrinter);
  const [draft, setDraft] = useState(() => printerSettingsDraft(initialPrinter));
  const command = usePrinterSettingsCommand(printer.id);
  const validation = useFormValidation();
  const lifecycle = useCommandLifecycle();
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [discarded, setDiscarded] = useState(false);

  if (
    initialPrinter.edit_epoch === printer.edit_epoch &&
    initialPrinter.edit_version === printer.edit_version &&
    canSchedulePrinter(initialPrinter) !== canSchedulePrinter(printer)
  ) {
    const { capabilities, operator_release_required } = initialPrinter;
    setPrinter({ ...printer, capabilities, operator_release_required });
    if (draft.operatorReleaseRequired === printer.operator_release_required)
      setDraft({ ...draft, operatorReleaseRequired: operator_release_required });
  }

  const compact = modalActions !== undefined;
  const unsaved = unsavedPrinterSettings(printer, draft);
  const dirty = Object.values(unsaved).some(Boolean);
  const saving = command.busy || !!modalActions?.saving;

  function edit(change: Partial<PrinterSettingsDraft>) {
    setDraft((current) => ({ ...current, ...change }));
  }

  function adopt(snapshot: PrinterRead) {
    setPrinter(snapshot);
    setDraft(printerSettingsDraft(snapshot));
    setError(null);
  }

  async function save(revised: boolean) {
    if (!canEdit || saving || modalActions?.saveBlocked) return;
    if (!revised && (command.blocked || (!compact && !dirty))) return;
    if (element.current && !validation.validate(element.current)) return;
    const session = getSessionVersion();
    const current = () => lifecycle.isCurrent(session);
    setError(null);
    try {
      modalActions?.setSaving(true);
      const updated = await command.save(printer, printerSettingsUpdate(printer, draft), revised);
      if (!current()) return;
      adopt(updated);
      await afterSave?.();
      if (!current()) return;
      setSaved(true);
      setDiscarded(false);
      toast.success(uiText("Printer settings saved"));
      onSaved?.();
    } catch (err) {
      if (!current()) return;
      setError(userMessage(err));
      toast.error(err);
    } finally {
      modalActions?.setSaving(false);
    }
  }

  return {
    printer,
    draft,
    edit,
    compact,
    unsaved,
    dirty,
    saving,
    saved,
    discarded,
    error,
    canSave:
      canEdit &&
      !modalActions?.saveBlocked &&
      !command.blocked &&
      Boolean(draft.name.trim()) &&
      (compact || dirty),
    canDiscard: !saving && (compact || (dirty && !command.blocked)),
    discard: () => {
      adopt(printer);
      setDiscarded(true);
    },
    validation,
    submit: (event: FormEvent) => {
      event.preventDefault();
      void save(false);
    },
    review: {
      state: command.state,
      open: () => {
        void command.review().catch((err) => {
          if (lifecycle.isLive()) setError(userMessage(err));
        });
      },
      adopt: () => adopt(command.adopt()),
      save: () => {
        void save(true);
      },
    },
  };
}

export type PrinterSettingsForm = ReturnType<typeof usePrinterSettingsForm>;
