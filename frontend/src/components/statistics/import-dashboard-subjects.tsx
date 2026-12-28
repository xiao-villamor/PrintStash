import { useState } from "react";

import type { ScopeChoices } from "@/components/statistics/dashboard-panel";
import { Button } from "@/components/ui/button";
import { OptionPicker } from "@/components/ui/option-picker";
import type { DashboardPanel, SubjectPreview } from "@/lib/api/dashboards";
import {
  panelsReading,
  SUBJECT_COPY,
  subjectTitle,
  type ImportSubject,
  type ImportTargets,
} from "@/lib/dashboard-import";
import { panelTitle } from "@/lib/dashboard-panels";
import { uiText } from "@/lib/locale";

type Named = { id: number; name: string };

function withMatches(options: readonly Named[], subjects: readonly SubjectPreview[]): Named[] {
  const listed = new Map(options.map((option) => [option.id, option]));
  for (const { match } of subjects) if (match && !listed.has(match.id)) listed.set(match.id, match);
  return [...listed.values()];
}

function usedIn(readers: readonly DashboardPanel[]) {
  return readers.length === 1 && readers[0]
    ? panelTitle(readers[0])
    : uiText("dashboards.importPanels", { count: readers.length });
}

function SubjectField({
  subject,
  usage,
  options,
  target,
  onChoose,
}: {
  subject: ImportSubject;
  usage: string;
  options: readonly Named[];
  target: number | null | undefined;
  onChoose: (target: number | null) => void;
}) {
  const copy = SUBJECT_COPY[subject.kind];
  return (
    <OptionPicker
      label={subjectTitle(subject)}
      placeholder={uiText(copy.pick)}
      selectedDescription={uiText("dashboards.importUsedIn", { panels: usage })}
      value={target ?? null}
      options={options.map((option) => ({ value: option.id, label: option.name }))}
      onChange={onChoose}
      other={{
        label: uiText(copy.all),
        selected: target === null,
        onSelect: () => onChoose(null),
      }}
    />
  );
}

/** What each printer and collection in the file is here; the matched ones stay folded. */
export function ImportDashboardSubjects({
  subjects,
  panels,
  choices,
  targets,
  onChange,
}: {
  subjects: readonly ImportSubject[];
  panels: readonly DashboardPanel[];
  choices: ScopeChoices;
  targets: ImportTargets;
  onChange: (targets: ImportTargets) => void;
}) {
  const [changing, setChanging] = useState(false);
  const options = {
    printer: withMatches(
      choices.printers,
      subjects.filter(({ kind }) => kind === "printer"),
    ),
    collection: withMatches(
      choices.collections,
      subjects.filter(({ kind }) => kind === "collection"),
    ),
  };
  const matched = subjects.filter(({ match }) => match !== null);
  const asked = [...subjects.filter(({ match }) => match === null), ...(changing ? matched : [])];
  const left = subjects.filter(({ key }) => !targets.has(key));
  return (
    <>
      {asked.length > 2 && left.length > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm text-muted-foreground">
            {uiText("dashboards.importLeft", { count: left.length })}
          </p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-auto min-h-8 py-1 whitespace-normal pointer-coarse:min-h-11"
            onClick={() =>
              onChange(new Map([...targets, ...left.map(({ key }) => [key, null] as const)]))
            }
          >
            {uiText("dashboards.importRest")}
          </Button>
        </div>
      )}
      {asked.map((subject) => (
        <SubjectField
          key={subject.key}
          subject={subject}
          usage={usedIn(panelsReading(panels, subject))}
          options={options[subject.kind]}
          target={targets.get(subject.key)}
          onChoose={(target) => onChange(new Map(targets).set(subject.key, target))}
        />
      ))}
      {matched.length > 0 && !changing && (
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0 text-sm">
            <p>{uiText("dashboards.importMatched", { count: matched.length })}</p>
            <p className="truncate text-muted-foreground">
              {matched.map(({ match }) => match?.name).join(", ")}
            </p>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="pointer-coarse:h-11"
            onClick={() => setChanging(true)}
          >
            {uiText("dashboards.importChange")}
          </Button>
        </div>
      )}
    </>
  );
}
