import { useState } from "react";
import { Box, Download, Eye, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ReadFailure } from "@/components/read-failure";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { FileRead, ModelRead } from "@/types";
import type {
  SliceCatalog,
  SliceProfile,
  SliceSettings,
  SliceStatus,
  SliceTarget,
  SlicingEngine,
} from "@/types/slicing";
import { RevisionSettings } from "./revision-settings";
import { Controls } from "./controls";
import { History } from "./history";
import { materialOptions, offline } from "./materials";
import { Prepare } from "./prepare";
import { Profiles } from "./profiles";
import { Readiness } from "./results";
import { projectFits } from "./sources";
import { Review } from "./review";
import { TransferPart } from "./transfer-part";
import { canStep, editBook } from "./plate-edits";
import type { EditPlate, PlateHistory } from "./plate-state";
import {
  activePlate,
  changePlate,
  changeProcess,
  createBook,
  resetResults,
  snapshot,
  type LoadedPlate,
  type PlateBook,
} from "./plate-book";
import { PlateBar } from "./plate-bar";
import { inspectPlate, printableBed, type PrintableBed } from "./placement";
import { previewable, running } from "./queries";
import { fields, validSetting } from "./settings";
import type { SliceText } from "./text";
import { useCommands } from "./use-commands";
import { WorkspaceTitle } from "./workspace-title";
import { useWorkspaceShortcuts } from "./use-shortcuts";

interface Props {
  text: SliceText;
  file: FileRead;
  model: ModelRead;
  pieces: LoadedPlate[];
  initialBook?: { book: PlateBook; defaults: SliceSettings };
  replay: SliceStatus | null;
  status: SliceStatus | null;
  error: Error | null;
  retry: () => void;
  engine: SlicingEngine;
  engines: SlicingEngine[];
  catalog: SliceCatalog;
  onSelect: (id: string | null) => void;
  onEngine: (id: string, book: PlateBook, defaults: SliceSettings) => void;
  openSlice: (file: FileRead, id: string) => void;
  back: (revision?: number | null) => void;
  fresh: () => void;
}

function restoredTarget(replay: SliceStatus | null): SliceTarget {
  if (!replay) return offline;
  const { printer_id, feed_id, filament_profile_id } = replay.plan.configuration;
  return { printer_id, feed_id, filament_profile_id };
}

function plateIssue(history: PlateHistory, bed: PrintableBed, text: SliceText) {
  if (history.issue) return text(history.issue);
  const conflict = inspectPlate(history.present.items, bed);
  if (!conflict) return null;
  if ("index" in conflict) return text(conflict.kind, { index: conflict.index + 1 });
  return text("overlap", {
    left: conflict.left + 1,
    right: conflict.right + 1,
    gap: bed.clearance ?? 2,
  });
}

function configuration(
  book: PlateBook,
  target: SliceTarget,
  spoolId: number | null,
  engine: SlicingEngine,
  profile: SliceProfile,
) {
  const { files, ...plates } = snapshot(book);
  return {
    files,
    input: {
      ...target,
      spool_id: target.feed_id ? spoolId : null,
      engine_id: engine.id,
      profile_id: profile.id,
      profile_sha256: profile.sha256,
      ...plates,
    },
  };
}

function useEditor({
  file,
  text,
  pieces,
  initialBook,
  replay,
  status,
  error,
  engine,
  engines,
  catalog,
  onSelect,
}: Props) {
  const [profile, setProfile] = useState(replay?.plan.profile ?? catalog.profiles[0]);
  const [target, setTarget] = useState(() => restoredTarget(replay));
  const [spoolId, setSpoolId] = useState(
    replay?.plan.configuration.spool_id ?? replay?.plan.target?.feed?.spool_id ?? null,
  );
  const [book, setBook] = useState(() =>
    initialBook
      ? changeProcess(initialBook.book, initialBook.defaults, profile.defaults)
      : createBook(pieces, profile.defaults, replay),
  );
  const { history, settings, imported, request } = activePlate(book);
  const [showOutput, setShowOutput] = useState(Boolean(replay));
  const commands = useCommands(file, text, (receipt) => {
    setBook((value) => changePlate(value, { request: receipt.id }));
    setShowOutput(true);
    onSelect(receipt.id);
  });
  const result = status?.id === request ? status : null;
  const active = running(result);
  const locked = Boolean(commands.busy) || active || Boolean(request && !result && !error);
  const available = previewable(result);
  const preview = showOutput && available && result;
  const { present: layout } = history;
  const bed = printableBed(profile, settings);
  const issue = projectFits(
    book.plates.map((p) => p.history.present.items),
    file.size_bytes,
  )
    ? plateIssue(history, bed, text)
    : text("projectLimit");
  const invalid = fields.find((field) => !validSetting(field, settings, profile));
  const live =
    engines.some((item) => item.id === engine.id && item.binary_sha256 === engine.binary_sha256) &&
    catalog.profiles.some((item) => item.id === profile.id && item.sha256 === profile.sha256);
  const { stale: staleTarget } = materialOptions(catalog, profile, target, spoolId);
  const canRun = !locked && live && !staleTarget && !invalid && !issue && !error;

  function change() {
    commands.clear();
    setBook((value) => changePlate(value, { request: null }));
    setShowOutput(false);
  }
  function setSettings(settings: SliceSettings, imported: string | null = null) {
    change();
    setBook((value) => changePlate(value, { settings, imported }));
  }
  function selectTarget(target: SliceTarget) {
    change();
    setBook((value) => resetResults(value));
    setTarget(target);
    setSpoolId(materialOptions(catalog, profile, target).feed?.spool_id ?? null);
  }
  function selectProfile(next: SliceProfile) {
    change();
    setProfile(next);
    setBook((value) => changeProcess(value, profile.defaults, next.defaults));
    if (staleTarget) return;
    const assignment = materialOptions(catalog, next, target);
    setTarget(assignment.selected);
    if (!assignment.feed) setSpoolId(null);
  }
  function edit(action: EditPlate) {
    const next = editBook(book, action);
    if (activePlate(next).history.present.items !== layout.items) {
      commands.clear();
      setShowOutput(false);
    }
    setBook(next);
  }
  function submit(run: boolean) {
    if (!canRun) return;
    const { files, input } = configuration(book, target, spoolId, engine, profile);
    commands.submit(input, files, run);
  }
  function download() {
    if (!locked && available && result) commands.download(result);
  }
  const sourceName = file.original_filename;
  const mixed = book.plates.some((plate) =>
    plate.history.present.items.some((piece) => piece.source.file !== null),
  );
  function selectBook(next: PlateBook) {
    if (locked) return;
    const id = activePlate(next).request;
    commands.clear();
    setBook(next);
    setShowOutput(Boolean(preview && id));
    setPrepared(true);
    onSelect(id);
  }
  const notice = !live
    ? text(engines.length ? "readOnly" : "engineOff")
    : staleTarget
      ? text("staleTarget")
      : null;

  const [prepared, setPrepared] = useState(!previewable(replay));
  function switchMode(output: boolean) {
    if (!output) setPrepared(true);
    setShowOutput(output);
  }
  useWorkspaceShortcuts(!preview, () => submit(true), available ? download : null);
  return {
    result,
    active,
    available,
    preview,
    switchMode,
    prepared,
    commands,
    book,
    selectBook,
    locked,
    mixed,
    canRun,
    submit,
    download,
    sourceName,
    notice,
    bed,
    layout,
    profile,
    imported,
    target,
    spoolId,
    settings,
    live,
    invalid,
    issue,
    selectTarget,
    selectProfile,
    edit,
    setSettings,
  };
}

function WorkspaceHeader({
  text,
  model,
  back,
  openSlice,
  editor,
}: Pick<Props, "text" | "model" | "back" | "openSlice"> & {
  editor: ReturnType<typeof useEditor>;
}) {
  const {
    result,
    active,
    available,
    preview,
    switchMode,
    commands,
    locked,
    mixed,
    canRun,
    submit,
    download,
  } = editor;
  return (
    <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 px-5 pt-4 @min-[64rem]/model-detail:grid @min-[64rem]/model-detail:grid-cols-[1fr_auto_1fr]">
      <div className="flex min-w-0 items-center gap-3">
        <WorkspaceTitle name={model.name} back={() => back()} />
        <PlateBar
          text={text}
          bed={editor.bed}
          book={editor.book}
          disabled={locked || Boolean(editor.invalid)}
          readOnly={!editor.live}
          onChange={editor.selectBook}
        />
      </div>
      <div
        role="group"
        aria-label={uiText("slicing.action")}
        className="inline-flex items-center gap-0.5 rounded-lg border bg-card p-0.75"
      >
        <Button
          variant="ghost"
          size="sm"
          aria-pressed={!preview}
          className={cn(!preview && "bg-accent text-accent-foreground")}
          onClick={() => switchMode(false)}
        >
          <Box className="size-4" />
          {text("prepare")}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          aria-pressed={Boolean(preview)}
          disabled={!available}
          className={cn(preview && "bg-accent text-accent-foreground")}
          onClick={() => switchMode(true)}
        >
          <Eye className="size-4" />
          {text("preview")}
        </Button>
      </div>
      <div className="flex flex-wrap items-center justify-end gap-2">
        <History
          text={text}
          openSlice={openSlice}
          model={model}
          current={result}
          disabled={Boolean(commands.busy)}
        />
        {active && result ? (
          <Button
            size="sm"
            variant="outline"
            onClick={() => commands.cancel(result.id)}
            loading={commands.busy === "cancel"}
          >
            {commands.busy === "cancel" ? text("cancel") : uiText("Cancel")}
          </Button>
        ) : preview ? (
          <Button
            size="sm"
            variant={mixed || preview.stage === "saved" ? "default" : "outline"}
            disabled={locked}
            title={text("download") + " (Ctrl+G)"}
            onClick={download}
            loading={commands.busy === "export"}
          >
            <Download className="size-4" />
            {text(commands.busy === "export" ? "export" : "download")}
          </Button>
        ) : (
          <Button
            size="sm"
            title={text("run") + " (Ctrl+R)"}
            disabled={!canRun}
            loading={commands.busy === "submit"}
            onClick={() => submit(true)}
          >
            <Layers className="size-4" />
            {text(commands.busy === "submit" ? "submit" : "run")}
          </Button>
        )}
      </div>
    </header>
  );
}

function SettingsInspector({
  props,
  editor,
}: {
  props: Props;
  editor: ReturnType<typeof useEditor>;
}) {
  const { file, model, text, error, retry, catalog, engine, engines, onEngine, fresh } = props;
  const {
    live,
    locked,
    notice,
    selectTarget,
    profile,
    target,
    book,
    imported,
    selectProfile,
    settings,
    setSettings,
    invalid,
    preview,
    commands,
    result,
    mixed,
    canRun,
    submit,
  } = editor;
  return (
    <aside
      aria-label={text("processSettings")}
      className="model-detail-inspector flex min-h-0 w-[430px] shrink-0 flex-col overflow-hidden rounded-lg border border-outline-variant bg-card"
    >
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3">
        {notice && (
          <div className="mb-3 space-y-2">
            <p role={live ? "alert" : "status"}>{notice}</p>
            {(live || engines.length > 0) && (
              <Button
                size="sm"
                variant="outline"
                disabled={locked}
                onClick={live ? () => selectTarget(offline) : fresh}
              >
                {text(live ? "offline" : "fresh")}
              </Button>
            )}
          </div>
        )}
        <fieldset disabled={locked || !live} className="min-w-0 space-y-5">
          <Profiles
            text={text}
            catalog={live ? catalog : { ...catalog, profiles: [profile] }}
            engines={live ? engines : [engine]}
            engine={engine}
            profile={profile}
            target={target}
            spoolId={editor.spoolId}
            onEngine={(id) => onEngine(id, book, profile.defaults)}
            imported={imported}
            restore={
              <RevisionSettings
                file={file}
                text={text}
                revisions={model.files}
                profiles={catalog.profiles}
                apply={(capture) => {
                  if (capture.profile.id !== profile.id) selectProfile(capture.profile);
                  setSettings(capture.settings, capture.name);
                }}
              />
            }
            onProfile={selectProfile}
            onTarget={selectTarget}
          />
          <Controls
            plateNumber={book.plates.length > 1 ? book.selected : null}
            text={text}
            profile={profile}
            values={settings}
            onChange={setSettings}
          />
          {invalid && (
            <p className="text-destructive" role="alert">
              {text("invalidSetting", { name: text(invalid.key) })}
            </p>
          )}
        </fieldset>
        {error && <ReadFailure title={text("readFailed")} error={error} onRetry={retry} />}
      </div>
      {!preview && (
        <Readiness
          text={text}
          commands={commands}
          status={result}
          mixed={mixed}
          ready={canRun}
          validate={() => submit(false)}
          enableSupport={() => setSettings({ ...settings, enable_support: true })}
        />
      )}
    </aside>
  );
}

export function Editor(props: Props) {
  const { model, text, back, error, retry } = props;
  const editor = useEditor(props);
  const {
    available,
    result,
    preview,
    prepared,
    commands,
    sourceName,
    notice,
    locked,
    live,
    bed,
    layout,
    book,
    issue,
    edit,
  } = editor;
  return (
    <div className="model-detail-page flex h-full flex-col">
      <WorkspaceHeader
        text={text}
        model={model}
        back={back}
        openSlice={props.openSlice}
        editor={editor}
      />
      {available && result && (
        <div className="min-h-0 flex-1" hidden={!preview}>
          <Review
            key={result.id}
            catalog={preview && live ? props.catalog : null}
            text={text}
            status={result}
            commands={commands}
            modelName={model.name}
            sourceName={sourceName}
            openRevisions={() => back(result.revision_file_id)}
            notice={notice}
            error={error}
            retry={retry}
          />
        </div>
      )}
      {(prepared || !preview) && (
        <div hidden={Boolean(preview)} className="min-h-0 flex-1">
          <div className="model-detail-layout h-full text-sm">
            <div className="model-detail-visual">
              <div className="relative flex min-h-96 flex-1 flex-col overflow-hidden rounded-lg border border-outline-variant bg-muted">
                <Prepare
                  text={text}
                  bed={bed}
                  layout={layout}
                  disabled={locked || !live || Boolean(preview)}
                  undo={canStep(book, "undo")}
                  redo={canStep(book, "redo")}
                  transfer={
                    <TransferPart
                      text={text}
                      book={book}
                      profile={editor.profile}
                      disabled={locked || !live || Boolean(preview) || Boolean(editor.invalid)}
                      onChange={editor.selectBook}
                    />
                  }
                  issue={issue}
                  edit={edit}
                  add={(file) => commands.add(file, (piece) => edit({ kind: "add", piece, bed }))}
                />
              </div>
            </div>
            <SettingsInspector props={props} editor={editor} />
          </div>
        </div>
      )}
    </div>
  );
}
