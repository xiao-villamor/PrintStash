import { useCollectionSearch } from "@/lib/queries";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryReader } from "./use-library-reader";

export type LibraryAccess = ReturnType<typeof useLibraryAccess>;

/**
 * What this reader may create in the open folder, and whether they may upload
 * anywhere. The probe answers the latter without listing every folder. Even
 * administrators wait for the selected parent's identity before creating.
 */
export function useLibraryAccess(
  reader: LibraryReader,
  address: LibraryAddress,
  { collection }: LibraryDestination,
) {
  const { isAuthenticated, isAdmin } = reader;
  const probe = useCollectionSearch("", "edit", { enabled: isAuthenticated && !isAdmin });
  const editsFolder = reader.canEdit(collection);
  const administersFolder = reader.canAdminister(collection);
  const canUpload =
    isAuthenticated &&
    (editsFolder || (!probe.isError && (probe.data?.pages[0]?.items.length ?? 0) > 0));
  const located = address.collection === null || collection !== null;
  return {
    probe,
    editsFolder,
    administersFolder,
    canCreateCollection: administersFolder && located,
    deniesCreation: isAuthenticated && located && !administersFolder,
    deniesUpload: isAuthenticated && located && !canUpload && !probe.isPending && !probe.isError,
    canCreateMultipart: isAuthenticated && address.section === "models" && editsFolder,
    canUpload,
    canUploadHere: address.collection === null ? canUpload : editsFolder,
    uploadCollection: editsFolder ? address.collection : null,
  };
}
