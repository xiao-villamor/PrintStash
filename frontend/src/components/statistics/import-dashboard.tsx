import { useMutation } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import { useRef, useState } from "react";

import { JsonFilePicker, type JsonFilePickerHandle } from "@/components/json-file-picker";
import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { OptionPicker } from "@/components/ui/option-picker";
import {
  importDashboard,
  previewDashboardImport,
  type Dashboard,
  type DashboardImportPreview,
  type SubjectChoice,
  type SubjectPreview,
} from "@/lib/api/dashboards";
import { parseApiError, userMessage } from "@/lib/errors";
import { readJsonFile, UnreadableJsonFile } from "@/lib/json-file";
import { uiText } from "@/lib/locale";
import type { JsonValue } from "@/types/json";

type Targets = ReadonlyMap<number, number | null>;

const matched = (subjects: readonly SubjectPreview[]): Targets =>
  new Map(subjects.flatMap(({ id, match }) => (match ? [[id, match.id] as const] : [])));

const choicesOf = (targets: Targets): SubjectChoice[] =>
  [...targets].map(([source, target]) => ({ source, target }));

const decided = (subjects: readonly SubjectPreview[], targets: Targets) =>
  subjects.every(({ id }) => targets.has(id));

function SubjectPicker({
  label,
  allLabel,
  subject,
  options,
  targets,
  onChange,
}: {
  label: string;
  allLabel: string;
  subject: SubjectPreview;
  options: readonly { id: number; name: string }[];
  targets: Targets;
  onChange: (targets: Targets) => void;
}) {
  const { id, match } = subject;
  const choose = (target: number | null) => onChange(new Map(targets).set(id, target));
  const listed =
    match && !options.some((option) => option.id === match.id) ? [match, ...options] : options;
  return (
    <OptionPicker
      label={label}
      value={targets.get(id) ?? null}
      options={listed.map((option) => ({ value: option.id, label: option.name }))}
      onChange={choose}
      other={{
        label: allLabel,
        selected: targets.get(id) === null,
        onSelect: () => choose(null),
      }}
    />
  );
}

function importError(error: Error) {
  const { status, code } = parseApiError(error);
  if (status === 409) return uiText("dashboards.nameTaken");
  if (code === "dashboard_subject_unavailable") return uiText("dashboards.importUnavailable");
  return userMessage(error);
}

function ImportForm({
  file,
  preview,
  choices,
  onClose,
  onImported,
}: {
  file: JsonValue;
  preview: DashboardImportPreview;
  choices: ScopeChoices;
  onClose: () => void;
  onImported: (dashboard: Dashboard) => void;
}) {
  const [name, setName] = useState(preview.name);
  const [printers, setPrinters] = useState(() => matched(preview.printers));
  const [collections, setCollections] = useState(() => matched(preview.collections));
  const save = useMutation({
    mutationFn: () =>
      importDashboard({
        file,
        name: name.trim(),
        printers: choicesOf(printers),
        collections: choicesOf(collections),
      }),
    onSuccess: onImported,
  });
  const asks = preview.printers.length + preview.collections.length > 0;
  const ready =
    name.trim() !== "" &&
    decided(preview.printers, printers) &&
    decided(preview.collections, collections);
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && !save.isPending) save.mutate();
      }}
    >
      <FormField label={uiText("dashboards.name")} htmlFor="import-dashboard-name">
        <Input
          id="import-dashboard-name"
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
          maxLength={80}
        />
      </FormField>
      {asks && <p className="text-sm text-muted-foreground">{uiText("dashboards.importChoose")}</p>}
      {preview.printers.map((subject) => (
        <SubjectPicker
          key={subject.id}
          label={
            subject.name === null
              ? uiText("dashboards.importUnnamedPrinter", { id: subject.id })
              : uiText("dashboards.importPrinter", { name: subject.name })
          }
          allLabel={uiText("dashboards.allPrinters")}
          subject={subject}
          options={choices.printers}
          targets={printers}
          onChange={setPrinters}
        />
      ))}
      {preview.collections.map((subject) => (
        <SubjectPicker
          key={subject.id}
          label={
            subject.name === null
              ? uiText("dashboards.importUnnamedCollection", { id: subject.id })
              : uiText("dashboards.importCollection", { name: subject.name })
          }
          allLabel={uiText("dashboards.allCollections")}
          subject={subject}
          options={choices.collections}
          targets={collections}
          onChange={setCollections}
        />
      ))}
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {importError(save.error)}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" onClick={onClose}>
          {uiText("Cancel")}
        </Button>
        <Button type="submit" loading={save.isPending} disabled={!ready}>
          {uiText("Import")}
        </Button>
      </div>
    </form>
  );
}

function readError(error: Error) {
  return error instanceof UnreadableJsonFile || parseApiError(error).status === 422
    ? uiText("dashboards.importUnreadable")
    : userMessage(error);
}

/** Opens a dashboard file, asks what its printers and collections are here, and stores it. */
export function ImportDashboard({
  choices,
  variant = "ghost",
  onImported,
}: {
  choices: ScopeChoices;
  variant?: "ghost" | "outline";
  onImported: (dashboard: Dashboard) => void;
}) {
  const picker = useRef<JsonFilePickerHandle>(null);
  const read = useMutation({
    mutationFn: async (picked: File) => {
      const file = await readJsonFile(picked);
      return { file, preview: await previewDashboardImport(file) };
    },
  });
  return (
    <>
      <JsonFilePicker
        ref={picker}
        label={uiText("dashboards.importFile")}
        onPick={(file) => read.mutate(file)}
      />
      <Button
        type="button"
        variant={variant}
        size={variant === "ghost" ? "sm" : undefined}
        className={variant === "ghost" ? "text-muted-foreground pointer-coarse:h-11" : undefined}
        loading={read.isPending}
        onClick={() => picker.current?.open()}
      >
        <Upload aria-hidden className="size-4" />
        {uiText("Import")}
      </Button>
      <Modal
        open={read.isSuccess || read.isError}
        onClose={read.reset}
        title={uiText("dashboards.importTitle")}
        className="max-w-md"
      >
        {read.isSuccess && (
          <ImportForm
            file={read.data.file}
            preview={read.data.preview}
            choices={choices}
            onClose={read.reset}
            onImported={(dashboard) => {
              read.reset();
              onImported(dashboard);
            }}
          />
        )}
        {read.isError && (
          <div className="space-y-4">
            <p role="alert" className="text-sm text-destructive">
              {readError(read.error)}
            </p>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={read.reset}>
                {uiText("Cancel")}
              </Button>
              <Button type="button" onClick={() => picker.current?.open()}>
                {uiText("dashboards.importAnother")}
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </>
  );
}
