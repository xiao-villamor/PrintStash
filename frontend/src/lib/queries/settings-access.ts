/** What one person can open and use, read and changed from that person's side. */
import {
  infiniteQueryOptions,
  queryOptions,
  useMutation,
  useQueryClient,
  type InfiniteData,
  type QueryKey,
} from "@tanstack/react-query";
import {
  grantUserCollections,
  listUserCollections,
  listUserPrinters,
  readUserAccess,
} from "@/lib/api/auth";
import { setCameraGrant } from "@/lib/api/printer-cameras";
import { deletePrinterPermission, updatePrinterPermission } from "@/lib/api/printers";
import {
  deleteCollectionPermission,
  grantAllCollectionPermissions,
  updateCollectionPermission,
} from "@/lib/api/taxonomy";
import { parseApiError } from "@/lib/errors";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type {
  CameraRole,
  CollectionGrantPage,
  CollectionRole,
  PrinterRole,
  UserPrinterAccess,
} from "@/types";

export const accessKeys = {
  counts: (actorId: number | null) => ["user-access", actorId, "counts"] as const,
  collections: (actorId: number | null, userId: number) =>
    ["user-access", actorId, "collections", userId] as const,
  printers: (actorId: number | null, userId: number) =>
    ["user-access", actorId, "printers", userId] as const,
};

const PRIVATE_READ = { staleTime: 0, gcTime: 0, retry: false } as const;

export function userAccessOptions(actorId: number | null) {
  return queryOptions({
    queryKey: accessKeys.counts(actorId),
    queryFn: ({ signal }) => readUserAccess({ signal }),
    enabled: actorId !== null,
    ...PRIVATE_READ,
  });
}

export function userCollectionsOptions(actorId: number | null, userId: number) {
  return infiniteQueryOptions({
    queryKey: accessKeys.collections(actorId, userId),
    queryFn: ({ pageParam, signal }) => listUserCollections(userId, pageParam, { signal }),
    // SAFETY: the first page has no cursor; later pages carry the server's string.
    initialPageParam: null as string | null,
    getNextPageParam: (page: CollectionGrantPage) => page.next_cursor,
    enabled: actorId !== null,
    ...PRIVATE_READ,
  });
}

export function userPrintersOptions(actorId: number | null, userId: number) {
  return queryOptions({
    queryKey: accessKeys.printers(actorId, userId),
    queryFn: ({ signal }) => listUserPrinters(userId, { signal }),
    enabled: actorId !== null,
    ...PRIVATE_READ,
  });
}

export function accessDenied(error: Error): boolean {
  return [401, 403, 404].includes(parseApiError(error).status);
}

interface AccessGesture {
  actorId: number;
  session: number;
  userId: number;
}

export type AccessChange =
  | {
      kind: "add-collections";
      collectionIds: number[];
      role: CollectionRole;
      includeDescendants: boolean;
    }
  | { kind: "add-every-collection"; role: CollectionRole }
  | {
      kind: "collection";
      collectionId: number;
      role: CollectionRole;
      includeDescendants: boolean;
    }
  | { kind: "remove-collection"; collectionId: number }
  | { kind: "printer"; printerId: number; role: PrinterRole | null }
  | { kind: "camera"; printerId: number; role: CameraRole | null };

export type AccessCommand = AccessGesture & { change: AccessChange };

async function write(userId: number, change: AccessChange): Promise<void> {
  switch (change.kind) {
    case "add-collections":
      await grantUserCollections(userId, {
        collection_ids: change.collectionIds,
        role: change.role,
        include_descendants: change.includeDescendants,
      });
      return;
    case "add-every-collection":
      await grantAllCollectionPermissions(userId, change.role);
      return;
    case "collection":
      await updateCollectionPermission(change.collectionId, userId, {
        role: change.role,
        include_descendants: change.includeDescendants,
      });
      return;
    case "remove-collection":
      await deleteCollectionPermission(change.collectionId, userId);
      return;
    case "printer":
      if (change.role === null) await deletePrinterPermission(change.printerId, userId);
      else await updatePrinterPermission(change.printerId, userId, change.role);
      return;
    case "camera":
      await setCameraGrant(change.printerId, userId, change.role);
      return;
  }
}

function affectedList({ actorId, userId, change }: AccessCommand): QueryKey {
  return change.kind === "printer" || change.kind === "camera"
    ? accessKeys.printers(actorId, userId)
    : accessKeys.collections(actorId, userId);
}

function changedCollections(
  data: InfiniteData<CollectionGrantPage>,
  change: Extract<AccessChange, { kind: "collection" | "remove-collection" }>,
): InfiniteData<CollectionGrantPage> {
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      items: page.items.flatMap((item) =>
        item.collection_id !== change.collectionId
          ? [item]
          : change.kind === "remove-collection"
            ? []
            : [{ ...item, role: change.role, include_descendants: change.includeDescendants }],
      ),
    })),
  };
}

/**
 * One change, written as soon as it is chosen.
 *
 * Several rows can be changing at once, so an acknowledged change edits only its
 * own row of the cached list. The list is read again afterwards for what the
 * server counts, such as the Models a grant opens.
 */
export function useAccessCommand() {
  const client = useQueryClient();
  return useMutation({
    retry: false,
    onMutate: async (command: AccessCommand) => {
      requireSessionVersion(command.session);
      await client.cancelQueries({ queryKey: affectedList(command) });
      requireSessionVersion(command.session);
    },
    mutationFn: async ({ session, userId, change }: AccessCommand) => {
      requireSessionVersion(session);
      await write(userId, change);
    },
    onSuccess: async (_result, command) => {
      requireSessionVersion(command.session);
      const { actorId, userId, change } = command;
      await client.cancelQueries({ queryKey: affectedList(command) });
      requireSessionVersion(command.session);
      if (change.kind === "collection" || change.kind === "remove-collection")
        client.setQueryData<InfiniteData<CollectionGrantPage>>(
          accessKeys.collections(actorId, userId),
          (data) => data && changedCollections(data, change),
        );
      if (change.kind === "printer" || change.kind === "camera")
        client.setQueryData<UserPrinterAccess[]>(accessKeys.printers(actorId, userId), (rows) =>
          rows?.map((row) =>
            row.printer_id !== change.printerId
              ? row
              : change.kind === "printer"
                ? { ...row, role: change.role }
                : { ...row, camera_role: change.role },
          ),
        );
    },
    onSettled: (_result, _error, command) => {
      if (command.session !== getSessionVersion()) return;
      void client.invalidateQueries({ queryKey: affectedList(command) });
      void client.invalidateQueries({ queryKey: accessKeys.counts(command.actorId) });
    },
  });
}
