import { useState } from "react";
import type { CollectionCreateOutcome } from "@/components/new-collection-card";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { LibraryAccess } from "./use-library-access";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryReader } from "./use-library-reader";

export const COLLECTION_NAME_LIMIT = 100;

export type CollectionCreation = ReturnType<typeof useCollectionCreation>;

/**
 * A new collection under the open folder, from the dialog, a link or the inline
 * card. It waits for the open folder to load: until then the collection would
 * land at the root.
 */
export function useCollectionCreation(
  { isAuthenticated, showAuthRequiredToast }: LibraryReader,
  address: LibraryAddress,
  { collection: parent, createCollectionRequested: requested }: LibraryDestination,
  { administersFolder }: LibraryAccess,
) {
  const { createCollection } = useTaxonomyCommands();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);
  const [requestSeen, setRequestSeen] = useState(false);
  if (requestSeen !== requested) {
    setRequestSeen(requested);
    if (requested) setOpen(true);
  }
  function close() {
    setOpen(false);
    setName("");
  }

  async function create(name: string): Promise<CollectionCreateOutcome> {
    if (!isAuthenticated) {
      showAuthRequiredToast();
      return { status: "reported" };
    }
    if (!administersFolder) {
      toast.warning(uiText("Admin access required"));
      return { status: "reported" };
    }
    if (address.collection !== null && parent === null) return { status: "reported" };
    try {
      await createCollection({ name, parent_id: parent?.id ?? null });
      toast.success(uiText('Collection "{value1}" created', { value1: String(name) }));
      return { status: "saved" };
    } catch (error) {
      if (parseApiError(error).status === 409) {
        return {
          status: "invalid",
          message: uiText('A collection named "{value1}" already exists here.', {
            value1: String(name),
          }),
        };
      }
      toast.error(error);
      return { status: "reported" };
    }
  }

  return {
    create,
    toggle() {
      if (open) close();
      else setOpen(true);
    },
    form: {
      open,
      name,
      nameError,
      close,
      cancel() {
        close();
        setNameError(null);
      },
      rename(value: string) {
        setName(value);
        setNameError(null);
      },
      async submit() {
        const trimmed = name.trim();
        if (!trimmed) {
          setNameError(uiText("Enter a collection name."));
          return;
        }
        setNameError(null);
        const outcome = await create(trimmed);
        if (outcome.status === "invalid") setNameError(outcome.message);
        else if (outcome.status === "saved") close();
      },
    },
  };
}
