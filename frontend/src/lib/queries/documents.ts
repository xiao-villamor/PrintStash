import { acceptsEditingSnapshot } from "@/features/library/editing";
import type { EditingBase } from "@/types/editing";
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createDocument,
  deleteDocument,
  getDocument,
  listDocuments,
  listModelDocuments,
  listSharedDocuments,
  updateDocument,
  uploadDocument,
  type DocumentCreate,
  type DocumentListQuery,
} from "@/lib/api/documents";
import { libraryChanged, libraryWrite } from "@/lib/library-changes";
import { queryKeys } from "@/lib/query-client";
import { requireSessionVersion } from "@/lib/session-transport";
import type { DocumentListItem, DocumentRead, DocumentVisibility } from "@/types";

export const documentKeys = {
  all: queryKeys.documents,
  shared: ["documents", "shared"] as const,
  lists: ["documents", "list"] as const,
  list: ({ collection, direct, q }: DocumentListQuery) =>
    ["documents", "list", "collection", collection, direct, q] as const,
  modelList: (id: number, offset: number) => ["documents", "list", "model", id, offset] as const,
  detail: (id: number | null) => ["documents", "detail", id] as const,
};

type DocumentScope =
  | ({ kind: "collection" } & DocumentListQuery)
  | { kind: "model"; id: number; offset: number };

export function useDocuments(scope: DocumentScope) {
  return useQuery({
    queryKey:
      scope.kind === "model"
        ? documentKeys.modelList(scope.id, scope.offset)
        : documentKeys.list(scope),
    queryFn: ({ signal }) =>
      scope.kind === "model"
        ? listModelDocuments(scope.id, scope.offset, { signal })
        : listDocuments(scope, { signal }),
  });
}

export function useSharedDocuments(modelId: number, collectionId: number, offset: number) {
  return useQuery({
    queryKey: [...documentKeys.shared, modelId, collectionId, offset],
    queryFn: ({ signal }) => listSharedDocuments(modelId, offset, signal),
    staleTime: 0,
    gcTime: 0,
  });
}

export function documentDetailOptions(id: number | null) {
  return queryOptions({
    queryKey: documentKeys.detail(id),
    queryFn: ({ signal }) => {
      if (id === null) throw new Error("Document id is required");
      return getDocument(id, signal);
    },
    enabled: id !== null,
  });
}

export function useDocument(id: number | null) {
  return useQuery(documentDetailOptions(id));
}

/** Confirmed writes publish only after obsolete reads have been cancelled. */
export function useDocumentMutations() {
  const client = useQueryClient();
  const cancel = () => client.cancelQueries({ queryKey: documentKeys.all });
  const prepare = async ({ session }: { session: number }) => {
    const version = session;
    requireSessionVersion(version);
    await cancel();
    requireSessionVersion(version);
    return version;
  };
  const assertSession = (version: number | undefined) => {
    if (version === undefined) throw new Error("Document mutation session context is required");
    requireSessionVersion(version);
  };
  const publish = async (
    document: DocumentRead,
    version: number | undefined,
    observedEpoch: string | null = null,
  ) => {
    assertSession(version);
    await cancel();
    assertSession(version);
    const current = client.getQueryData<DocumentRead>(documentKeys.detail(document.id));
    if (
      current &&
      current.edit_epoch !== document.edit_epoch &&
      !acceptsEditingSnapshot(current, document, observedEpoch)
    )
      throw new Error("Editing history changed during publication");
    client.setQueryData<DocumentRead>(documentKeys.detail(document.id), (current) =>
      acceptsEditingSnapshot(current, document, observedEpoch) ? document : current,
    );
    for (const [key, items] of client.getQueriesData<DocumentListItem[]>({
      queryKey: documentKeys.lists,
    })) {
      assertSession(version);
      if (!items) continue;
      const scope = key[3];
      client.setQueryData(
        key,
        items.flatMap((item) => {
          if (item.id !== document.id || !acceptsEditingSnapshot(item, document, observedEpoch))
            return [item];
          const matches =
            key[2] === "model"
              ? document.model_id === scope
              : document.model_id === null && (scope === null || scope === document.collection);
          return matches ? [document] : [];
        }),
      );
    }
  };
  const publishChange = (version: number | undefined) => {
    assertSession(version);
    void client.invalidateQueries({ queryKey: documentKeys.shared });
    void libraryChanged(client, { kind: "documents" }, version);
  };
  const refreshLists = (version: number | undefined) => {
    assertSession(version);
    void client.invalidateQueries({ queryKey: documentKeys.lists });
    publishChange(version);
  };
  return {
    create: useMutation({
      mutationFn: ({
        payload,
        key,
        session,
      }: {
        payload: DocumentCreate;
        key: string;
        session: number;
      }) => {
        requireSessionVersion(session);
        return libraryWrite(client, "published", () => createDocument(payload, key));
      },
      onMutate: prepare,
      onSuccess: async (document, _, version) => {
        await publish(document, version);
        refreshLists(version);
      },
    }),
    upload: useMutation({
      mutationFn: (
        input: { file: File; session: number } & (
          | { modelId: number }
          | { collectionId: number | null; modelVisibility?: DocumentVisibility }
        ),
      ) => {
        requireSessionVersion(input.session);
        return libraryWrite(client, "published", () => {
          if ("modelId" in input)
            return uploadDocument(input.file, null, undefined, { modelId: input.modelId });
          return uploadDocument(
            input.file,
            input.collectionId,
            undefined,
            input.modelVisibility ? { modelVisibility: input.modelVisibility } : undefined,
          );
        });
      },
      onMutate: prepare,
      onSuccess: async (document, _, version) => {
        await publish(document, version);
        refreshLists(version);
      },
    }),
    update: useMutation({
      mutationFn: ({
        id,
        payload,
        editVersion,
        session,
      }: {
        id: number;
        editVersion: EditingBase;
        session: number;
        payload: Parameters<typeof updateDocument>[1];
      }) => {
        requireSessionVersion(session);
        return libraryWrite(client, "published", () => updateDocument(id, payload, editVersion));
      },
      onMutate: async (input) => {
        const observedEpoch =
          client.getQueryData<DocumentRead>(documentKeys.detail(input.id))?.edit_epoch ?? null;
        const session = await prepare(input);
        return { session, observedEpoch };
      },
      onSuccess: async (document, _, context) => {
        if (!context) throw new Error("Document mutation context is required");
        await publish(document, context.session, context.observedEpoch);
        refreshLists(context.session);
      },
    }),
    remove: useMutation({
      mutationFn: ({ id, session }: { id: number; session: number }) => {
        requireSessionVersion(session);
        return libraryWrite(client, "published", () => deleteDocument(id));
      },
      onMutate: prepare,
      onSuccess: async (_, { id }, version) => {
        assertSession(version);
        await cancel();
        assertSession(version);
        client.removeQueries({ queryKey: documentKeys.detail(id) });
        assertSession(version);
        client.setQueriesData<DocumentListItem[]>({ queryKey: documentKeys.lists }, (items) => {
          assertSession(version);
          return items?.filter((item) => item.id !== id);
        });
        publishChange(version);
      },
    }),
  };
}
