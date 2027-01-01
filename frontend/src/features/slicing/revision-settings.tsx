import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { TabBar } from "@/components/ui/tabs";
import { useAuth } from "@/lib/auth-context";
import { SavedPresets } from "./preset-library";
import { ImportPreset } from "./preset-import";
import { preferenceKey, usePresetPreferences } from "./preset-preferences";
import { ReadFailure } from "@/components/read-failure";
import { listModelSettings } from "@/lib/api/slicer-profiles";
import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";
import type { SliceProfile, SliceSettings } from "@/types/slicing";
import { capturedSettings, type Captured } from "./captured";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  file: FileRead;
  revisions: FileRead[];
  profiles: SliceProfile[];
  profile: SliceProfile;
  settings: SliceSettings;
  apply: (captured: Captured) => void;
}

function Choices({ text, file, revisions, profiles, apply }: Props) {
  const query = useInfiniteQuery({
    queryKey: ["slicer-profiles", "model", file.model_id],
    queryFn: ({ pageParam, signal }) => listModelSettings(file.model_id, pageParam, { signal }),
    initialPageParam: 0,
    getNextPageParam: (page) => page.next_before_id ?? undefined,
    retry: false,
  });
  const choices =
    query.data?.pages.flatMap((page) =>
      page.items.flatMap((item) => {
        const capture = capturedSettings(file, revisions, item, profiles);
        return capture ? [{ id: item.file_id, capture }] : [];
      }),
    ) ?? [];
  if (query.isError)
    return (
      <ReadFailure
        error={query.error}
        title={text("readFailed")}
        onRetry={() => void query.refetch()}
      />
    );
  if (query.isPending) return <p>{uiText("Loading…")}</p>;
  return (
    <div className="space-y-3">
      {!choices.length && !query.hasNextPage && (
        <p className="text-sm text-muted-foreground">{text("capturedEmpty")}</p>
      )}
      <ul className="divide-y">
        {choices.map(({ id, capture }) => (
          <li key={id} className="flex items-center gap-3 py-2">
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm">{capture.name}</p>
              <p className="text-xs text-muted-foreground">
                {capture.profile.process} · {capture.profile.filament}
              </p>
            </div>
            <Button size="sm" variant="outline" onClick={() => apply(capture)}>
              {text("applyCaptured")}
            </Button>
          </li>
        ))}
      </ul>
      {query.hasNextPage && (
        <Button
          size="sm"
          variant="outline"
          loading={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          {text("moreCaptured")}
        </Button>
      )}
    </div>
  );
}

type Tab = "presetSaved" | "fromRevision" | "presetImport";

function PresetDialog({ scope, ...props }: Props & { scope: string }) {
  const { text, profiles, profile, settings, file, revisions, apply } = props;
  const [active, setActive] = useState<Tab>("presetSaved");
  const preferences = usePresetPreferences(scope, profiles);
  const tabs: Tab[] = ["presetSaved"];
  if (
    revisions.some(
      (item) =>
        item.file_type === "gcode" &&
        item.model_id === file.model_id &&
        item.design_version_id === file.design_version_id,
    )
  )
    tabs.push("fromRevision");
  tabs.push("presetImport");
  const problem = preferences.failure ?? preferences.problem;
  return (
    <div className="space-y-4">
      <TabBar
        variant="section"
        label={text("presetTitle")}
        tabs={tabs.map((key) => ({ key, label: text(key) }))}
        active={active}
        onChange={(next) => {
          preferences.clear();
          setActive(next);
        }}
      />
      {active === "fromRevision" ? (
        <>
          <p className="text-sm text-muted-foreground">{text("capturedNote")}</p>
          <Choices {...props} />
        </>
      ) : (
        <>
          {problem && (
            <div
              role="alert"
              className="flex items-center justify-between gap-2 text-sm text-destructive"
            >
              <p>{text(problem)}</p>
              {(preferences.failure || problem === "presetConflict") && (
                <Button size="sm" variant="outline" onClick={preferences.reload}>
                  {uiText("Retry")}
                </Button>
              )}
            </div>
          )}
          {!preferences.failure &&
            (active === "presetSaved" ? (
              <SavedPresets
                preferences={preferences}
                text={text}
                profile={profile}
                settings={settings}
                apply={apply}
              />
            ) : (
              <ImportPreset
                preferences={preferences}
                text={text}
                profile={profile}
                profiles={profiles}
                apply={apply}
              />
            ))}
        </>
      )}
    </div>
  );
}

export function RevisionSettings(props: Props) {
  const { text } = props;
  const [open, setOpen] = useState(false);
  const { user, verified } = useAuth();
  if (!user || verified === false) return null;
  const scope = preferenceKey(user);
  return (
    <>
      <Button size="sm" variant="link" className="h-auto p-0 text-xs" onClick={() => setOpen(true)}>
        {text("presetOpen")}
      </Button>
      <Modal open={open} onClose={() => setOpen(false)} title={text("presetTitle")}>
        {open && (
          <PresetDialog
            key={scope}
            scope={scope}
            {...props}
            apply={(capture) => {
              props.apply(capture);
              setOpen(false);
            }}
          />
        )}
      </Modal>
    </>
  );
}
