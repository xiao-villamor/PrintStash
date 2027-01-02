import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { ArrowUpRight, Layers, Loader2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SlicerOpenButton } from "@/components/slicer-open-button";
import { WorkspaceTitle } from "./workspace-title";
import { ReadFailure } from "@/components/read-failure";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { useRequireAuth } from "@/lib/use-require-auth";
import { uiText } from "@/lib/locale";
import { ApiError } from "@/lib/errors";
import type { FileRead, ModelRead } from "@/types";
import type { SliceCatalog, SliceProfile, SliceStatus, SlicingEngine } from "@/types/slicing";
import { Editor, type EditorDraft } from "./editor";
import { EnginePicker } from "./engine-picker";
import {
  engineDisplayLabel,
  installedEngine,
  readPreferredEngine,
  SLICING_GUIDE,
} from "./engine-preference";
import { chooseImportProfile, prepareProject } from "./project";
import { ProjectReview, type AcceptedProject } from "./project-review";
import { canSlice, modelHref, sliceHref, sliceSource } from "./entry";
import { History } from "./history";
import { catalogFailure, catalogOptions, enginesOptions } from "./queries";
import { loadPlate, loadProject, sameSource, type LoadedProject } from "./sources";
import { useSliceText, type SliceText } from "./text";
import { useStatus } from "./use-status";

function Loading() {
  return (
    <div
      role="status"
      className="flex h-full items-center justify-center gap-2 text-sm text-muted-foreground"
    >
      <Loader2 className="size-5 animate-spin" />
      {uiText("Loading…")}
    </div>
  );
}

interface WorkspaceProps {
  model: ModelRead;
  text: SliceText;
  openSlice: (file: FileRead, id?: string) => void;
  back: (revision?: number | null) => void;
}
interface ProjectProps extends WorkspaceProps {
  source: FileRead | null;
  id: string | null;
  accept: (file: FileRead, id: string | null) => void;
}

function Frame({
  model,
  back,
  children,
  actions,
}: {
  model: ModelRead;
  back: WorkspaceProps["back"];
  children: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="model-detail-page flex h-full flex-col">
      <header className="flex shrink-0 items-center justify-between gap-3 px-5 pt-4">
        <WorkspaceTitle name={model.name} back={() => back()} />
        {actions}
      </header>
      <div className="m-auto max-w-lg space-y-3 p-5 text-sm">{children}</div>
    </div>
  );
}

function Setup({
  model,
  back,
  text,
  openSlice,
  error,
  retry,
  file,
  offline,
  missing,
  hasDraft,
  children,
}: WorkspaceProps & {
  children?: ReactNode;
  hasDraft: boolean;
  file: FileRead;
  error: Error | null;
  retry: () => void;
  offline: string[];
  missing: boolean;
}) {
  return (
    <Frame
      model={model}
      back={back}
      actions={
        <History text={text} model={model} current={null} openSlice={openSlice} disabled={false} />
      }
    >
      {children}
      {error ? (
        <ReadFailure title={text("unavailable")} error={error} onRetry={retry} />
      ) : missing ? (
        <>
          <p role="alert">{text("engineMissing")}</p>
          {!hasDraft && (
            <Button variant="outline" size="sm" onClick={() => openSlice(file)}>
              {text("fresh")}
            </Button>
          )}
        </>
      ) : offline.length ? (
        <div role="status">
          {offline.map((message) => (
            <p key={message}>{message}</p>
          ))}
        </div>
      ) : (
        <>
          <Layers aria-hidden className="size-5 text-muted-foreground" />
          <h2 className="text-xl font-semibold">{text("disabled")}</h2>
          <p className="leading-relaxed text-muted-foreground">{text("setup")}</p>
        </>
      )}
      <div className="flex flex-wrap items-center gap-2 pt-2">
        <Button asChild size="sm">
          <a href={SLICING_GUIDE} target="_blank" rel="noreferrer">
            {text("guide")}
            <ArrowUpRight aria-hidden className="size-4" />
          </a>
        </Button>
        <SlicerOpenButton fileId={file.id} fileType={file.file_type} size="sm" outline />
        {!error && (
          <Button size="sm" variant="ghost" onClick={retry}>
            <RefreshCw aria-hidden className="size-4" />
            {uiText("Retry")}
          </Button>
        )}
      </div>
    </Frame>
  );
}

function Project(props: ProjectProps) {
  const { model, source, text, back, id, accept } = props;
  const [opened, setOpened] = useState<number | null>(null);
  const status = useStatus(model.id, id);
  const denied = status.error instanceof ApiError && [401, 403, 404].includes(status.error.status);
  const file = source ?? sliceSource(model, String(opened ?? status.data?.source_file_id));
  const mismatch =
    status.data && (status.data.id !== id || !file || !sameSource(file, status.data));
  if (!file || (id && ((!status.data && !opened) || denied || mismatch))) {
    if (status.error || mismatch)
      return (
        <Frame model={model} back={back}>
          <ReadFailure
            title={text("readFailed")}
            error={status.error ?? new ApiError(409, "slicing_stale", "")}
            onRetry={() => void status.refetch()}
          />
          {file && (
            <Button size="sm" variant="outline" onClick={() => props.openSlice(file)}>
              {text("fresh")}
            </Button>
          )}
        </Frame>
      );
    return <Loading />;
  }
  if (!opened) setOpened(file.id);
  return (
    <Opened
      {...props}
      file={file}
      status={status.data ?? null}
      error={status.error}
      retry={() => void status.refetch()}
      onSelect={(next) => {
        if (next === id) return;
        accept(file, next);
      }}
    />
  );
}

function reviewSeed(
  data: LoadedProject,
  engine: SlicingEngine,
  catalog: SliceCatalog,
  initialProfile?: SliceProfile,
) {
  if (!catalog.profiles.length) return;
  const profile = initialProfile ?? chooseImportProfile(data.manifest, catalog.profiles);
  const prepared = prepareProject(data, profile, catalog, engine, "project");
  const { book } = prepared.incompatible
    ? prepareProject(data, profile, catalog, engine, "geometry")
    : prepared;
  return { book, profile };
}

function useEngineCatalog(
  text: SliceText,
  pinned: SlicingEngine | undefined,
  choice: SlicingEngine | undefined,
  wanted: string | null,
) {
  const [preferred] = useState(readPreferredEngine);
  const engines = useQuery(enginesOptions());
  const installed =
    (pinned || engines.isSuccess) && engines.data?.enabled ? engines.data.engines : [];
  const unavailable = engines.data?.unavailable ?? [];
  const offline = unavailable.map((row) =>
    text("engineOffline", { name: engineDisplayLabel([...installed, ...unavailable], row) }),
  );
  const engine =
    pinned ??
    (choice
      ? installedEngine(installed, choice)
      : wanted === null
        ? (installed.find((item) => item.id === preferred) ?? installed[0])
        : installed.find((item) => item.id === wanted));
  const engineId = engine ? (installedEngine(installed, engine)?.id ?? null) : null;
  const catalog = useQuery({
    ...catalogOptions(engineId),
    ...(!pinned && choice && { staleTime: 0 }),
  });
  function refresh() {
    void engines.refetch();
    if (engineId) void catalog.refetch();
  }
  return {
    installed,
    engine,
    offline,
    catalog,
    refresh,
    setupError: engines.error ?? catalog.error,
    discoveryFailure: catalogFailure(engines),
    loading:
      engines.isPending ||
      (!pinned && engines.isFetching) ||
      Boolean(engineId && (catalog.isPending || (!pinned && catalog.isFetching))),
  };
}

function usePlateGeometry(file: FileRead, replay: SliceStatus | null, enabled: boolean) {
  return useQuery({
    queryKey: ["slicing", "plate", file.id, file.sha256, replay?.id ?? null],
    queryFn: async ({ signal }) =>
      file.file_type === "stl"
        ? loadPlate(file, replay, signal)
        : loadProject(file, replay, signal),
    enabled,
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
}

function Opened(
  props: WorkspaceProps & {
    file: FileRead;
    status: SliceStatus | null;
    error: Error | null;
    retry: () => void;
    onSelect: (id: string | null) => void;
  },
) {
  const { text, model, file, back, openSlice } = props;
  const search = useSearchParams();
  const [handoff] = useState(() => ({
    engine: search.get("sliceEngine"),
    profile: search.get("sliceProfile"),
  }));
  const [replay] = useState(props.status);
  const [accepted, setAccepted] = useState<AcceptedProject | null>(null);
  const [pinned, setPinned] = useState<{
    engine: SlicingEngine;
    backdrop?: Pick<AcceptedProject, "book" | "profile">;
  } | null>(null);
  const [selected, setSelected] = useState<{
    engine: SlicingEngine;
    draft?: EditorDraft;
  } | null>(null);
  const restore = selected ? null : replay;
  const wanted = selected?.engine.id ?? handoff.engine;
  const { installed, engine, offline, catalog, refresh, setupError, discoveryFailure, loading } =
    useEngineCatalog(text, pinned?.engine ?? restore?.plan.engine, selected?.engine, wanted);
  const requestedProfile = selected || restore || accepted ? null : handoff.profile;
  const initialProfile = catalog.data?.profiles.find((p) => p.id === requestedProfile);
  const missing =
    !pinned &&
    !restore &&
    ((wanted !== null && !engine) ||
      (requestedProfile !== null && (!initialProfile || wanted === null)));
  const canChooseEngine =
    file.file_type !== "stl" && wanted === null && installed.length > 1 && !catalog.isPending;
  const ready = Boolean(
    pinned || restore || (catalog.isSuccess && catalog.data.profiles.length) || canChooseEngine,
  );
  const mesh = usePlateGeometry(file, replay, !missing && ready);
  if (!pinned && loading) return <Loading />;
  if (missing || !engine || !ready)
    return (
      <Setup
        {...props}
        error={setupError}
        retry={refresh}
        missing={missing}
        offline={offline}
        hasDraft={!!selected?.draft}
      >
        {(selected || !handoff.engine) && installed.length > 0 && (
          <EnginePicker
            text={text}
            engines={installed}
            current={engine}
            onSelect={(next) => setSelected({ engine: next, draft: selected?.draft })}
          />
        )}
      </Setup>
    );
  if (mesh.isError) {
    const attributed =
      mesh.error instanceof ApiError && mesh.error.code === "slicing_unsupported_color";
    const title = file.file_type === "stl" ? "badMesh" : "projectFailed";
    return (
      <Frame model={model} back={back}>
        <ReadFailure
          title={text(attributed ? "attributedStl" : title)}
          error={mesh.error}
          onRetry={attributed ? undefined : () => void mesh.refetch()}
        />
        {replay && (
          <Button variant="outline" size="sm" onClick={() => openSlice(file)}>
            {text("fresh")}
          </Button>
        )}
      </Frame>
    );
  }
  if (!mesh.data) return <Loading />;
  const imported = Array.isArray(mesh.data) ? null : mesh.data;
  const needsReview = imported && !replay && !accepted;
  const catalogData = (!pinned && catalog.error ? null : catalog.data) ?? {
    profiles: [],
    printers: [],
    filaments: [],
  };
  if (!pinned) {
    setPinned({
      engine,
      backdrop: needsReview ? reviewSeed(imported, engine, catalogData, initialProfile) : undefined,
    });
    return <Loading />;
  }
  const review = needsReview && (
    <ProjectReview
      discoveryFailure={discoveryFailure}
      initialProfile={initialProfile}
      text={text}
      data={imported}
      engines={installed}
      engine={engine}
      back={() => back()}
      onAccept={(value) => {
        setAccepted(value);
        setPinned({ engine: value.engine });
      }}
    />
  );
  if (review && !pinned.backdrop)
    return (
      <Frame model={model} back={back}>
        {review}
      </Frame>
    );
  return (
    <>
      <Editor
        {...props}
        key={engine.id + String(Boolean(needsReview))}
        pieces={Array.isArray(mesh.data) ? mesh.data : mesh.data.pieces}
        imported={Boolean(imported)}
        project={replay?.plan.project ?? accepted?.project ?? imported?.project}
        initialBook={selected ? undefined : (accepted ?? pinned.backdrop)}
        previous={selected?.draft}
        replay={restore}
        engine={engine}
        initialProfile={initialProfile}
        offline={offline}
        engines={installed}
        catalog={catalogData}
        catalogFailure={needsReview ? null : (discoveryFailure ?? catalogFailure(catalog))}
        onEngine={(id, draft) => {
          const next = installed.find((item) => item.id === id);
          if (!next) return;
          setPinned(null);
          setSelected({ engine: next, draft });
        }}
        fresh={() => openSlice(file)}
      />
      {review}
    </>
  );
}

export default function SlicingWorkspace({ model }: { model: ModelRead }) {
  const text = useSliceText();
  const router = useRouter();
  const search = useSearchParams();
  const location = useLocation();
  const auth = useRequireAuth();
  const requested = search.get("sliceId");
  const implicit = Boolean(requested) && !search.has("artifact");
  const file = implicit ? null : sliceSource(model, search.get("artifact"));
  function address(source: FileRead | null, id: string | null) {
    return JSON.stringify([model.id, source?.id, source?.design_version_id, source?.sha256, id]);
  }
  const proposal = [search.get("sliceEngine"), search.get("sliceProfile")];
  const current = JSON.stringify([address(file, requested), ...proposal]);
  const [project, setProject] = useState<{
    current: string;
    accepted: string | null;
    generation: number;
  }>({
    current,
    accepted: null,
    generation: 0,
  });
  if (project.current !== current) {
    setProject({
      current,
      accepted: null,
      generation: project.accepted === current ? project.generation : project.generation + 1,
    });
  }
  const navigation = { state: location.state, resetScroll: false };
  function back(revision?: number | null) {
    router.push(modelHref(model.id, search, revision), navigation);
  }
  function openSlice(source: FileRead, id?: string) {
    if (
      proposal.every((value) => value === null) &&
      (id ?? null) === requested &&
      source.id === file?.id
    ) {
      setProject({ current, accepted: null, generation: project.generation + 1 });
      return;
    }
    router.push(sliceHref(source, search, id), navigation);
  }
  if (!text) return <Loading />;
  if (
    !auth.isAuthenticated ||
    (model.effective_role !== "edit" && model.effective_role !== "admin")
  ) {
    return (
      <Frame model={model} back={back}>
        <p>{text("forbidden")}</p>
      </Frame>
    );
  }
  if (!file && !implicit) {
    const choices = model.files.filter(canSlice);
    return (
      <Frame model={model} back={back}>
        <p>{text(choices.length ? "chooseSource" : "needSource")}</p>
        {choices.map((source) => (
          <Button
            key={source.id}
            size="sm"
            variant="outline"
            className="block max-w-full truncate"
            onClick={() => openSlice(source)}
          >
            {source.original_filename}
          </Button>
        ))}
      </Frame>
    );
  }
  return (
    <Project
      key={project.generation}
      source={file}
      id={requested}
      text={text}
      model={model}
      back={back}
      openSlice={openSlice}
      accept={(source, id) => {
        setProject({ ...project, accepted: JSON.stringify([address(source, id), null, null]) });
        router.replace(sliceHref(source, search, id ?? undefined), navigation);
      }}
    />
  );
}
