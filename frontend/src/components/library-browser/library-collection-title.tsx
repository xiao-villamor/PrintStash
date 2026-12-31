import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { CollectionEditReview } from "@/components/collection-edit-review";
import { InlineTitleEditor } from "@/components/inline-title-editor";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { lookupCollectionById } from "@/lib/api";
import { parseApiError } from "@/lib/errors";
import { consumeCollectionRename, pendingCollectionRename } from "@/lib/keyboard-commands";
import { uiText } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { CollectionNodeRead } from "@/types";
import type { EditingBase } from "@/types/editing";
import { COLLECTION_NAME_LIMIT } from "./use-collection-creation";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryReader } from "./use-library-reader";
import type { LibraryResult } from "./use-library-result";

function useCollectionRename(
  { isAuthenticated, canAdminister }: LibraryReader,
  address: LibraryAddress,
  { resolved }: LibraryDestination,
  { entry, collection: displayed, refresh }: LibraryResult,
) {
  const { renameCollection } = useTaxonomyCommands();
  const allowed =
    isAuthenticated &&
    displayed !== null &&
    displayed.path === address.collection &&
    canAdminister(displayed);
  const [draft, setDraft] = useState<{
    entry: LibraryEntry;
    collection: CollectionNodeRead;
  } | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const lifetime = useRef(0);
  useLayoutEffect(
    () => () => {
      lifetime.current += 1;
    },
    [draft],
  );
  const followsMove =
    draft !== null &&
    displayed?.id === draft.collection.id &&
    address.collectionId === draft.collection.id &&
    (resolved?.path ?? address.collection) !== draft.collection.path &&
    canAdminister(displayed);
  if (
    draft !== null &&
    (entry.session !== getSessionVersion() || (!followsMove && (draft.entry !== entry || !allowed)))
  ) {
    setDraft(null);
    setName("");
    setBusy(false);
  }

  const open = useCallback(() => {
    if (!allowed || !displayed || busy || draft) return;
    setDraft({ entry, collection: displayed });
    setConflict(false);
    setName(displayed.name);
    setBusy(false);
  }, [allowed, displayed, busy, draft, entry]);
  useEffect(() => {
    function consumePending() {
      if (!allowed || !displayed || busy || draft) return;
      if (
        pendingCollectionRename()?.path === displayed.path &&
        consumeCollectionRename(displayed.path)
      )
        open();
    }
    function requested(event: Event) {
      if (!(event instanceof CustomEvent) || event.detail !== displayed?.path) return;
      if (pendingCollectionRename()) consumePending();
      else open();
    }
    consumePending();
    window.addEventListener("printstash:rename-collection", requested);
    return () => window.removeEventListener("printstash:rename-collection", requested);
  }, [allowed, displayed, busy, draft, open]);

  async function save(base?: EditingBase) {
    const target = draft;
    const trimmed = name.trim();
    if (!target || !trimmed || busy) return;
    const session = getSessionVersion();
    const started = lifetime.current;
    const isCurrent = () => session === getSessionVersion() && lifetime.current === started;
    setBusy(true);
    try {
      const updated = await renameCollection(
        target.collection.id,
        trimmed,
        base ?? target.collection,
      );
      requireSessionVersion(session);
      if (!isCurrent()) return;
      setDraft(null);
      toast.success(uiText("collection.renameSuccess", { count: 1 }));
      if (updated.path === address.collection) void refresh();
      else
        address.rewrite((params) => {
          params.set("c", updated.path);
          params.set("cid", String(updated.id));
        });
    } catch (error) {
      if (!isCurrent()) return;
      if (parseApiError(error).status === 412) setConflict(true);
      else toast.error(error);
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  return {
    allowed,
    draft,
    name,
    setName,
    busy,
    conflict,
    open,
    save,
    close: () => setDraft(null),
    keepEditing: () => setConflict(false),
  };
}

/** The open folder's name, edited in place by whoever administers it. */
export function CollectionTitle({
  reader,
  address,
  destination,
  result,
}: {
  reader: LibraryReader;
  address: LibraryAddress;
  destination: LibraryDestination;
  result: LibraryResult;
}) {
  const rename = useCollectionRename(reader, address, destination, result);
  const { draft, busy } = rename;
  return (
    <>
      <InlineTitleEditor
        fieldLabel={uiText("inbox.collectionName")}
        maxLength={COLLECTION_NAME_LIMIT}
        title={
          result.unavailable
            ? uiText("library.collectionUnavailable")
            : (result.collection?.name ?? uiText("Library"))
        }
        canEdit={rename.allowed || draft !== null}
        open={draft !== null}
        onOpen={rename.open}
        onCancel={() => {
          if (!busy) rename.close();
        }}
        value={rename.name}
        onValueChange={rename.setName}
        onSave={() => rename.save()}
        saveBlocked={draft !== null && rename.conflict}
        busy={busy}
      />
      {draft && rename.conflict && (
        <div className="my-2 max-w-xl">
          <CollectionEditReview
            busy={busy}
            read={async (signal) =>
              (await lookupCollectionById(draft.collection.id, { signal })).collection
            }
            text={(latest) => latest.name}
            draft={rename.name}
            onKeepEditing={rename.keepEditing}
            onUseLatest={() => {
              rename.close();
              void result.refresh();
            }}
            onSaveDraft={rename.save}
          />
        </div>
      )}
    </>
  );
}
