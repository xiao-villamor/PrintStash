import type {
  DashboardImportPreview,
  DashboardPanel,
  SubjectChoice,
  SubjectPreview,
} from "@/lib/api/dashboards";
import { withCollection, withPrinter } from "@/lib/dashboard-panels";
import { panelScope } from "@/lib/dashboard-scope";
import { uiText } from "@/lib/locale";

export type SubjectKind = "printer" | "collection";
export type ImportSubject = SubjectPreview & { kind: SubjectKind; key: string };
/** The answer for each subject by key: an id here, or null for all of them. */
export type ImportTargets = ReadonlyMap<string, number | null>;

export const SUBJECT_COPY = {
  printer: {
    named: "dashboards.importPrinter",
    unnamed: "dashboards.importUnnamedPrinter",
    all: "dashboards.allPrinters",
    pick: "dashboards.importPickPrinter",
  },
  collection: {
    named: "dashboards.importCollection",
    unnamed: "dashboards.importUnnamedCollection",
    all: "dashboards.allCollections",
    pick: "dashboards.importPickCollection",
  },
} as const;

export function subjectTitle({ kind, id, name }: ImportSubject): string {
  return name === null
    ? uiText(SUBJECT_COPY[kind].unnamed, { id })
    : uiText(SUBJECT_COPY[kind].named, { name });
}

const keyOf = (kind: SubjectKind, id: number) => `${kind}-${id}`;

export function importSubjects(preview: DashboardImportPreview): ImportSubject[] {
  const of = (kind: SubjectKind, subjects: readonly SubjectPreview[]) =>
    subjects.map((subject) => ({ ...subject, kind, key: keyOf(kind, subject.id) }));
  return [...of("printer", preview.printers), ...of("collection", preview.collections)];
}

export function matchedTargets(subjects: readonly ImportSubject[]): ImportTargets {
  return new Map(subjects.flatMap(({ key, match }) => (match ? [[key, match.id] as const] : [])));
}

export function subjectChoices(
  subjects: readonly ImportSubject[],
  targets: ImportTargets,
  kind: SubjectKind,
): SubjectChoice[] {
  return subjects.flatMap((subject) => {
    const target = targets.get(subject.key);
    return subject.kind === kind && target !== undefined ? [{ source: subject.id, target }] : [];
  });
}

/** The panels narrowed to a subject. */
export function panelsReading(
  panels: readonly DashboardPanel[],
  { kind, id }: ImportSubject,
): DashboardPanel[] {
  return panels.filter((panel) => panel.kind !== "cost_report" && panelScope(panel)[kind] === id);
}

/** The panel as this vault will store it, or the subject it still waits for. */
export function placedPanel(
  panel: DashboardPanel,
  subjects: readonly ImportSubject[],
  targets: ImportTargets,
): { panel: DashboardPanel } | { waitsFor: ImportSubject } {
  if (panel.kind === "cost_report") return { panel };
  const scope = panelScope(panel);
  const waitsFor = subjects.find(({ kind, id, key }) => scope[kind] === id && !targets.has(key));
  if (waitsFor) return { waitsFor };
  const target = (kind: SubjectKind) => {
    const id = scope[kind];
    return id === null ? null : (targets.get(keyOf(kind, id)) ?? null);
  };
  return { panel: withCollection(withPrinter(panel, target("printer")), target("collection")) };
}
