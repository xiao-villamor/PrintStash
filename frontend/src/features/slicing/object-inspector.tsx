import { ArrowLeft } from "lucide-react";
import { InspectorSection } from "@/components/model-detail/inspector-section";
import { Button } from "@/components/ui/button";
import { TabBar } from "@/components/ui/tabs";
import type { SliceCatalog, SliceProfile, SliceSettings } from "@/types/slicing";
import { FilamentPalette, SlotPicker } from "./filament-palette";
import { ModifierPanel } from "./modifier-panel";
import { PaintPanel } from "./paint-panel";
import { PartControls } from "./part-controls";
import { activePlate, type PlateBook } from "./plate-book";
import type { BookEdit } from "./plate-edits";
import type { PartIssue } from "./part-policy";
import type { SliceText } from "./text";
import type { PartTools } from "./use-part-tools";

interface Props {
  tools: PartTools;
  text: SliceText;
  profile: SliceProfile;
  settings: SliceSettings;
  catalog: SliceCatalog;
  printerId: number | null;
  book: PlateBook;
  edit: (action: BookEdit) => void;
}

export function PartWarning({
  text,
  tools,
  book,
  review,
  enable,
}: Pick<Props, "text" | "tools" | "book"> & {
  review: (issue: PartIssue) => void;
  enable: () => void;
}) {
  const { issue, tab } = tools;
  if (!issue) return null;
  const { plate, object, kind } = issue;
  const here = plate === book.selected;
  const selected =
    here && activePlate(book).history.present.selected === object - 1 && tab === issue.tab;
  return (
    <div className="space-y-2">
      <p role="alert" className="text-destructive">
        {text(kind, { plate, object })}
      </p>
      {kind === "supportNeeded" && here ? (
        <Button size="sm" variant="outline" onClick={enable}>
          {text("enable_support")}
        </Button>
      ) : (
        !selected && (
          <Button size="sm" variant="outline" onClick={() => review(issue)}>
            {text("partReview")}
          </Button>
        )
      )}
    </div>
  );
}

function ObjectSettings({ tools, text, edit, settings, profile }: Props) {
  const {
    piece: { pose },
    slots,
    canEdit,
    multicolor,
  } = tools;
  return (
    <div className="space-y-4">
      {slots.length > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-muted-foreground">{text("partObjectFilament")}</span>
          <SlotPicker
            text={text}
            slots={slots}
            value={pose.filament ?? 1}
            disabled={!multicolor}
            onChange={(filament) => edit({ kind: "object", changes: { filament } })}
          />
        </div>
      )}
      {multicolor && slots.length < 2 && !canEdit && (
        <Button size="sm" variant="outline" onClick={() => tools.setTab("partFilaments")}>
          {text("partFilaments")}
        </Button>
      )}
      {(canEdit || pose.overrides) && (
        <>
          <PartControls
            text={text}
            inherited={settings}
            profile={profile}
            overrides={pose.overrides}
            disabled={!canEdit}
            change={(overrides) => edit({ kind: "object", changes: { overrides } })}
          />
          <p className="text-xs text-muted-foreground">{text("partDefaults")}</p>
        </>
      )}
    </div>
  );
}

export function ObjectInspector(props: Props) {
  const { text, tools, book, edit } = props;
  const { tab, tabs, setTab, piece } = tools;
  const name = text("objectNumber", { number: activePlate(book).history.present.selected + 1 });
  if (!tab) return null;
  return (
    <div className="space-y-3">
      <Button variant="ghost" size="sm" onClick={() => setTab(null)}>
        <ArrowLeft className="size-4" />
        {text("partBack")}
      </Button>
      <InspectorSection
        title={
          <span className="block max-w-88 truncate" title={piece.source.name}>
            {name} · {piece.source.name}
          </span>
        }
      >
        <TabBar
          variant="section"
          label={text("partTools")}
          className="mx-0 justify-between gap-1 border-y"
          tabs={tabs.map((key) => ({ key, label: text(key) }))}
          active={tab}
          onChange={(key) => setTab(key)}
        />
        <div className="px-1 pt-3">
          {tab === "partSettings" && <ObjectSettings {...props} />}
          {tab === "partFilaments" && <FilamentPalette {...props} />}
          {tab === "partPaint" && <PaintPanel {...props} />}
          {tab === "partModifiers" && (
            <ModifierPanel
              {...props}
              change={(modifiers) => edit({ kind: "object", changes: { modifiers } })}
            />
          )}
        </div>
      </InspectorSection>
    </div>
  );
}
