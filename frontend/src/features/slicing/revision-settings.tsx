import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { ReadFailure } from "@/components/read-failure";
import { listModelSettings } from "@/lib/api/slicer-profiles";
import { uiText } from "@/lib/locale";
import type { FileRead } from "@/types";
import type { SliceProfile } from "@/types/slicing";
import { capturedSettings, type Captured } from "./captured";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  file: FileRead;
  revisions: FileRead[];
  profiles: SliceProfile[];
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

export function RevisionSettings(props: Props) {
  const { file, revisions, text } = props;
  const [open, setOpen] = useState(false);
  if (
    !revisions.some(
      (item) => item.file_type === "gcode" && item.design_version_id === file.design_version_id,
    )
  )
    return null;
  return (
    <>
      <Button size="sm" variant="link" className="h-auto p-0 text-xs" onClick={() => setOpen(true)}>
        {text("fromRevision")}
      </Button>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={text("capturedTitle")}
        description={text("capturedNote")}
      >
        {open && (
          <Choices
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
