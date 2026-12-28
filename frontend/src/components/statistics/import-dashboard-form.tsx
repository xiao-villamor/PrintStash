import { useMutation } from "@tanstack/react-query";
import { FileJson } from "lucide-react";
import { useId, useState } from "react";

import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { ImportDashboardSubjects } from "@/components/statistics/import-dashboard-subjects";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { importDashboard, type Dashboard, type DashboardImportPreview } from "@/lib/api/dashboards";
import { importSubjects, subjectChoices, type ImportTargets } from "@/lib/dashboard-import";
import { parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { JsonValue } from "@/types/json";

function importError(error: Error) {
  return parseApiError(error).code === "dashboard_subject_unavailable"
    ? uiText("dashboards.importUnavailable")
    : userMessage(error);
}

export function ImportDashboardForm({
  source,
  file,
  preview,
  choices,
  targets,
  onTargets,
  onReplace,
  onCancel,
  onImported,
}: {
  source: string;
  file: JsonValue;
  preview: DashboardImportPreview;
  choices: ScopeChoices;
  targets: ImportTargets;
  onTargets: (targets: ImportTargets) => void;
  onReplace: () => void;
  onCancel: () => void;
  onImported: (dashboard: Dashboard) => void;
}) {
  const nameId = useId();
  const subjects = importSubjects(preview);
  const [name, setName] = useState(preview.name);
  const save = useMutation({
    mutationFn: () =>
      importDashboard({
        file,
        name: name.trim(),
        printers: subjectChoices(subjects, targets, "printer"),
        collections: subjectChoices(subjects, targets, "collection"),
      }),
    onSuccess: (dashboard) => onImported(dashboard),
  });
  const left = subjects.filter(({ key }) => !targets.has(key));
  const taken = save.isError && parseApiError(save.error).status === 409;
  return (
    <form
      className="space-y-5"
      onSubmit={(event) => {
        event.preventDefault();
        if (left.length === 0 && !save.isPending) save.mutate();
      }}
    >
      <div className="flex items-center gap-3 rounded-lg border bg-card px-4 py-3">
        <FileJson aria-hidden className="size-5 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1 text-sm">
          <p className="truncate font-medium">{source}</p>
          <p className="text-muted-foreground">
            {uiText("dashboards.importPanels", { count: preview.panels.length })}
          </p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="pointer-coarse:h-11"
          onClick={onReplace}
        >
          {uiText("Replace")}
        </Button>
      </div>
      <FormField
        label={uiText("dashboards.name")}
        htmlFor={nameId}
        error={taken ? uiText("dashboards.nameTaken") : undefined}
      >
        <Input
          id={nameId}
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            if (taken) save.reset();
          }}
          required
          maxLength={80}
        />
      </FormField>
      <ImportDashboardSubjects
        subjects={subjects}
        panels={preview.panels}
        choices={choices}
        targets={targets}
        onChange={onTargets}
      />
      {save.isError && !taken && (
        <p role="alert" className="text-sm text-destructive">
          {importError(save.error)}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <Button
          type="submit"
          className="pointer-coarse:h-11"
          loading={save.isPending}
          disabled={left.length > 0 || name.trim() === ""}
        >
          {uiText("Import")}
        </Button>
        <Button type="button" variant="outline" className="pointer-coarse:h-11" onClick={onCancel}>
          {uiText("Cancel")}
        </Button>
        <span className="ml-1 text-sm text-muted-foreground" aria-live="polite">
          {left.length > 0 && uiText("dashboards.importLeft", { count: left.length })}
        </span>
      </div>
    </form>
  );
}
