import { useState } from "react";
import { Download, Pencil, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { saveBlob } from "@/lib/api/request";
import { uiText } from "@/lib/locale";
import type { SliceProfile, SliceSettings } from "@/types/slicing";
import type { Captured } from "./captured";
import type { PresetPreferences } from "./preset-preferences";
import type { StoredPreset } from "./preset-process";
import { maxPresetName } from "./preset-source";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  preferences: PresetPreferences;
  apply: (capture: Captured) => void;
}

function SavedRow({ entry, text, preferences, apply }: Props & { entry: StoredPreset }) {
  const [action, setAction] = useState<"rename" | "delete" | null>(null);
  const [draft, setDraft] = useState(entry.name);
  const { name, capture } = entry;
  function cancel() {
    preferences.clear();
    setAction(null);
    setDraft(name);
  }
  if (action === "delete")
    return (
      <div className="flex items-center gap-2">
        <p className="min-w-0 flex-1 wrap-anywhere text-sm">
          {text("presetDeletePrompt", { name })}
        </p>
        <Button size="sm" variant="outline" onClick={cancel}>
          {uiText("Cancel")}
        </Button>
        <Button size="sm" variant="destructive" onClick={() => preferences.change(null, entry)}>
          {uiText("Delete")}
        </Button>
      </div>
    );
  if (action === "rename" && capture)
    return (
      <form
        className="flex items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (preferences.change({ ...capture, name: draft }, entry)) setAction(null);
        }}
      >
        <Input
          aria-label={text("presetNewName")}
          value={draft}
          required
          maxLength={maxPresetName}
          className="min-w-0 flex-1"
          onChange={(event) => setDraft(event.currentTarget.value)}
        />
        <Button size="sm" variant="outline" onClick={cancel}>
          {uiText("Cancel")}
        </Button>
        <Button size="sm" type="submit" disabled={!draft.trim()}>
          {uiText("Rename")}
        </Button>
      </form>
    );
  const renameLabel = text("presetRename", { name });
  const deleteLabel = text("presetDelete", { name });
  const exportLabel = text("presetExport", { name });
  return (
    <div className="flex items-center gap-1">
      <div className="min-w-0 flex-1 pe-1">
        <p className="truncate text-sm" title={name}>
          {name}
        </p>
        <p className="truncate text-xs text-muted-foreground" title={entry.profileId}>
          {capture
            ? capture.profile.process + " · " + capture.profile.filament
            : text("presetMissing")}
        </p>
      </div>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={renameLabel}
        title={renameLabel}
        disabled={!capture}
        onClick={() => setAction("rename")}
      >
        <Pencil className="size-4" />
      </Button>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={exportLabel}
        title={exportLabel}
        disabled={!capture}
        onClick={() =>
          saveBlob(new Blob([entry.json], { type: "application/json" }), name + ".json")
        }
      >
        <Download className="size-4" />
      </Button>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={deleteLabel}
        title={deleteLabel}
        onClick={() => setAction("delete")}
      >
        <Trash2 className="size-4" />
      </Button>
      <Button
        size="sm"
        variant="outline"
        className="ms-1"
        disabled={!capture}
        onClick={() => {
          if (capture) apply(capture);
        }}
      >
        {text("applyCaptured")}
      </Button>
    </div>
  );
}

export function SavedPresets({
  profile,
  settings,
  ...props
}: Props & { profile: SliceProfile; settings: SliceSettings }) {
  const { preferences, text } = props;
  const [draft, setDraft] = useState("");
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">{text("presetLocal")}</p>
      <form
        className="flex items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (preferences.change({ name: draft, profile, settings })) setDraft("");
        }}
      >
        <label className="min-w-0 flex-1 space-y-1">
          <span className="field-label">{text("presetName")}</span>
          <Input
            aria-label={text("presetName")}
            maxLength={maxPresetName}
            value={draft}
            required
            onChange={(event) => {
              preferences.clear();
              setDraft(event.currentTarget.value);
            }}
          />
        </label>
        <Button type="submit" disabled={!draft.trim()}>
          {text("presetSave")}
        </Button>
      </form>
      {preferences.entries.length > 0 && (
        <ul className="divide-y">
          {preferences.entries.map((entry) => (
            <li key={entry.name} className="py-2">
              <SavedRow entry={entry} {...props} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
