import { useState } from "react";
import { Box, Download, Eye } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ReadFailure } from "@/components/read-failure";
import { ApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { FileRead, ModelRead } from "@/types";
import type {
  ProjectSource,
  SliceCatalog,
  SliceProfile,
  SliceSettings,
  SliceStatus,
  SliceTarget,
  SlicingEngine,
} from "@/types/slicing";
import { RevisionSettings } from "./revision-settings";
import { Controls } from "./controls";
import { FilamentPalette, PaletteButton } from "./filament-palette";
import { History } from "./history";
import { installedEngine } from "./engine-preference";
import { materialOptions, offline } from "./materials";
import { Prepare } from "./prepare";
import { Profiles } from "./profiles";
import { Readiness } from "./results";
import { projectFits } from "./sources";
import { Review } from "./review";
import { TransferPart } from "./transfer-part";
import { canStep, editBook, type BookEdit } from "./plate-edits";
import { usePartTools } from "./use-part-tools";
import { ObjectInspector, PartWarning } from "./object-inspector";
import { SliceAll } from "./slice-all";
import type { PlateHistory } from "./plate-state";
import {
  activePlate,
  changePlate,
  changeProcess,
  clearPrinterSupplies,
  createBook,
  resetResults,
  switchPlate,
  type LoadedPlate,
  type PlateBook,
} from "./plate-book";
import { PlateBar } from "./plate-bar";
import { inspectPlate, printableBed, type PrintableBed } from "./placement";
import { previewable, type CatalogFailure } from "./queries";
import { fields, validSetting } from "./settings";
import { invalidSupportSlot, validateExpert } from "./expert";
import type { SliceText } from "./text";
import { usePlateJobs } from "./use-plate-jobs";
import { WorkspaceTitle } from "./workspace-title";
import { EngineRefreshFailure } from "./engine-picker";
import { useWorkspaceShortcuts } from "./use-shortcuts";

export interface EditorDraft {
  engine: SlicingEngine;
  profile: SliceProfile;
  book: PlateBook;
  target: SliceTarget;
  spoolId: number | null;
}

interface Props {
  text: SliceText;
  file: FileRead;
  model: ModelRead;
  pieces: LoadedPlate[];
  initialProfile?: SliceProfile;
  initialBook?: Pick<EditorDraft, "book" | "profile">;
  previous?: EditorDraft;
  imported?: boolean;
  project?: ProjectSource;
  replay: SliceStatus | null;
  status: SliceStatus | null;
  error: Error | null;
  retry: () => void;
  engine: SlicingEngine;
  engines: SlicingEngine[];
  offline?: string[];
  catalog: SliceCatalog;
  catalogFailure: CatalogFailure | null;
  onSelect: (id: string | null) => void;
  onEngine: (id: string, draft: EditorDraft) => void;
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

function invalidSetting(settings: SliceSettings, profile: SliceProfile, book: PlateBook) {
  const invalid = fields.find((field) => !validSetting(field, settings, profile));
  if (invalid) return invalid;
  if (
    (settings.expert && !validateExpert(settings.expert, profile)) ||
    invalidSupportSlot(settings, book.filaments?.length ?? 1)
  )
    return { key: "expert" as const };
}

function siblingIssue(book: PlateBook, profile: SliceProfile, text: SliceText) {
  for (const plate of book.plates) {
    if (plate.number === book.selected) continue;
    const invalid = invalidSetting(plate.settings, profile, book);
    const reason = invalid
      ? text("invalidSetting", { name: text(invalid.key) })
      : plateIssue(plate.history, printableBed(profile, plate.settings), text);
    if (reason) return text("allIssue", { number: plate.number, reason });
  }
  return null;
}

function useProjectDraft({
  pieces,
  initialBook,
  replay,
  catalog,
  initialProfile,
  previous,
  engine,
}: Props) {
  const recover = previous && installedEngine([engine], previous.engine) ? previous : null;
  const [profile, setProfile] = useState(
    () =>
      recover?.profile ??
      replay?.plan.profile ??
      initialBook?.profile ??
      initialProfile ??
      (previous &&
        catalog.profiles.find(
          (item) => item.id === previous.profile.id && item.sha256 === previous.profile.sha256,
        )) ??
      catalog.profiles[0],
  );
  const [target, setTarget] = useState(() => recover?.target ?? restoredTarget(replay));
  const [spoolId, setSpoolId] = useState(
    recover
      ? recover.spoolId
      : (replay?.plan.configuration.spool_id ?? replay?.plan.target?.feed?.spool_id ?? null),
  );
  const [book, setBook] = useState(() => {
    if (recover) return recover.book;
    if (previous) {
      const cleared = clearPrinterSupplies(previous.book);
      return previous.profile.id === profile.id && previous.profile.sha256 === profile.sha256
        ? resetResults(cleared)
        : changeProcess(cleared, previous.profile.defaults, profile.defaults);
    }
    return initialBook?.book ?? createBook(pieces, profile.defaults, replay);
  });
  return { profile, setProfile, target, setTarget, spoolId, setSpoolId, book, setBook };
}

function useEditor(props: Props) {
  const { file, text, project, replay, status, engine, engines, catalog, onSelect } = props;
  const { profile, setProfile, target, setTarget, spoolId, setSpoolId, book, setBook } =
    useProjectDraft(props);
  const { history, settings, imported, request } = activePlate(book);
  const [showOutput, setShowOutput] = useState(Boolean(replay));
  const current = status?.id === request ? status : null;
  const mismatch =
    previewable(current) && current?.plan.configuration.plate_number !== book.selected;
  const result = mismatch ? null : current;
  const error = mismatch ? new ApiError(409, "slicing_stale", "") : props.error;
  const reviewing = Boolean(project && !project.acknowledged && !replay);
  const { present: layout } = history;
  const bed = printableBed(profile, settings);
  const issue = projectFits(
    book.plates.map((p) => p.history.present.items),
    file.size_bytes,
  )
    ? plateIssue(history, bed, text)
    : text("projectLimit");
  const invalid = invalidSetting(settings, profile, book);
  const currentEngine = installedEngine(engines, engine);
  const parts = usePartTools(currentEngine ?? engine, catalog, profile, book, target, spoolId);
  const live =
    Boolean(currentEngine || props.catalogFailure?.kind === "offline") &&
    catalog.profiles.some((item) => item.id === profile.id && item.sha256 === profile.sha256);
  const { stale: staleTarget } = materialOptions(catalog, profile, target, spoolId);
  const profileReady = live && !props.catalogFailure && !staleTarget;
  const jobs = usePlateJobs({
    file,
    project,
    text,
    engine,
    profile,
    target,
    spoolId,
    book,
    setBook,
    setShowOutput,
    onSelect,
    result,
    error,
    ready: !reviewing && profileReady && !invalid && !issue && !parts.issue && !error,
    problem: siblingIssue(book, profile, text),
  });
  const { commands, submit, available } = jobs;
  const locked = reviewing || jobs.locked;
  const preview = showOutput && available && result;

  function change() {
    commands.clear();
    setBook((value) => changePlate(value, { request: null }));
    setShowOutput(false);
  }
  function setSettings(settings: SliceSettings, imported: string | null = null) {
    change();
    setBook((value) => changePlate(value, { settings, imported }));
  }
  function selectTarget(next: SliceTarget) {
    change();
    setBook((value) =>
      resetResults(next.printer_id === target.printer_id ? value : clearPrinterSupplies(value)),
    );
    setTarget(next);
    setSpoolId(materialOptions(catalog, profile, next).feed?.spool_id ?? null);
  }
  function selectProfile(next: SliceProfile) {
    change();
    setProfile(next);
    setBook((value) => changeProcess(value, profile.defaults, next.defaults));
    if (staleTarget) return;
    const assignment = materialOptions(catalog, next, target);
    if (target.printer_id !== assignment.selected.printer_id) setBook(clearPrinterSupplies);
    setTarget(assignment.selected);
    if (!assignment.feed) setSpoolId(null);
  }
  function edit(action: BookEdit) {
    const next = editBook(book, action);
    if (
      activePlate(next).history.present.items !== layout.items ||
      book.filaments !== next.filaments
    ) {
      commands.clear();
      setShowOutput(false);
    }
    setBook(next);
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
    ...jobs,
    error,
    result,
    preview,
    switchMode,
    prepared,
    book,
    parts,
    selectBook,
    locked,
    mixed,
    download,
    sourceName,
    notice: reviewing ? null : notice,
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
          previews={editor.previews}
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
          disabled={Boolean(commands.busy) || !!editor.sequence}
        />
        {editor.sequence ? (
          <Button
            size="sm"
            variant="outline"
            loading={editor.sequence.stopping}
            onClick={editor.cancelAll}
          >
            {text(editor.sequence.stopping ? "cancel" : "cancelAll")}
          </Button>
        ) : commands.state.kind === "working" &&
          commands.state.progress !== undefined &&
          commands.state.progress !== "sending" ? (
          <Button size="sm" variant="outline" onClick={commands.abortSubmission}>
            {uiText("Cancel")}
          </Button>
        ) : active && result ? (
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
          <SliceAll
            text={text}
            multiple={editor.book.plates.length > 1}
            canRun={canRun}
            submitting={commands.busy === "submit"}
            busy={locked}
            problem={editor.problem}
            run={() => submit(true)}
            all={editor.startAll}
          />
        )}
      </div>
    </header>
  );
}

interface InspectorProps {
  props: Props;
  editor: ReturnType<typeof useEditor>;
}

function ProfileNotice({ props, editor }: InspectorProps) {
  const { engines, text, fresh } = props;
  const { live, notice, locked, selectTarget } = editor;
  if (props.catalogFailure)
    return (
      <div className="mb-3">
        <EngineRefreshFailure text={text} failure={props.catalogFailure} />
      </div>
    );
  if (!notice) return null;
  return (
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
  );
}

function SettingsInspector({ props, editor }: InspectorProps) {
  const { file, model, text, retry, catalog, engine, engines, onEngine } = props;
  const {
    live,
    locked,
    error,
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
  const canManageFilaments = editor.parts.tabs.includes("partFilaments");
  const inspector = {
    tools: editor.parts,
    text,
    profile,
    settings,
    catalog,
    printerId: target.printer_id,
    book,
    edit: editor.edit,
  };
  return (
    <aside
      aria-label={text("processSettings")}
      className="model-detail-inspector flex min-h-0 w-[430px] shrink-0 flex-col overflow-hidden rounded-lg border border-outline-variant bg-card"
    >
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3">
        <ProfileNotice props={props} editor={editor} />
        <fieldset disabled={locked || !live} className="min-w-0 space-y-5">
          <PartWarning
            text={text}
            tools={editor.parts}
            book={book}
            enable={() => setSettings({ ...settings, enable_support: true })}
            review={(issue) => {
              editor.selectBook(
                editBook(switchPlate(book, issue.plate), {
                  kind: "select",
                  index: issue.object - 1,
                }),
              );
              editor.parts.setTab(issue.tab);
            }}
          />
          {editor.parts.tab ? (
            <ObjectInspector {...inspector} />
          ) : (
            <>
              {props.offline?.map((message) => (
                <p key={message} className="px-4 pt-3 text-xs text-muted-foreground">
                  {message}
                </p>
              ))}
              {live && engine.execution === "browser" && (
                <p className="px-4 pt-3 text-xs leading-relaxed text-muted-foreground">
                  {text("browserNotice")}
                </p>
              )}
              <Profiles
                palette={canManageFilaments && <PaletteButton {...inspector} />}
                text={text}
                catalog={live ? catalog : { ...catalog, profiles: [profile] }}
                engines={live ? engines : [engine]}
                engine={engine}
                profile={profile}
                target={target}
                spoolId={editor.spoolId}
                onEngine={(id) =>
                  onEngine(id, { engine, profile, book, target, spoolId: editor.spoolId })
                }
                imported={imported}
                restore={
                  <RevisionSettings
                    profile={profile}
                    settings={settings}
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
                palette={canManageFilaments && <FilamentPalette {...inspector} projectOnly />}
                filamentCount={book.filaments?.length ?? 1}
                plateNumber={book.plates.length > 1 ? book.selected : null}
                text={text}
                profile={profile}
                values={settings}
                onChange={setSettings}
              />
            </>
          )}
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
          sequence={editor.sequence}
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
                  plateNumber={book.selected}
                  text={text}
                  parts={editor.parts}
                  imported={props.imported}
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
