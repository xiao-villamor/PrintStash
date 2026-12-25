import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { acceptsEditingSnapshot } from "@/features/library/editing";
import { modelDetailOptions, type PublishModel } from "@/features/library/model-detail";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { getModel, updateModel } from "@/lib/api";
import { captureEditingBase, isNextEditingVersion, isSameEditingBase } from "@/lib/api/editing";
import { ApiError, isUnknownOutcome } from "@/lib/errors";
import { libraryWrite, savedEntry } from "@/lib/library-changes";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { UseRequireAuthReturn } from "@/lib/use-require-auth";
import type { ModelRead, TagRead } from "@/types";
import type { EditingBase } from "@/types/editing";
import type { ModelMetaEditor } from "./model-metadata-fields";
import { safeHttpUrl } from "./source-url";

type EditMode = "details" | "name" | "source" | "description";
type Problem = "conflict" | "unconfirmed";
type Review = {
  phase: "reviewed";
  problem: Problem;
  latest: ModelRead;
  publish: PublishModel;
  observedEpoch: string;
};
type Ready = { phase: "editing" } | Review;
type EditState =
  | { phase: "idle" }
  | Ready
  | { phase: "saving"; previous: Ready }
  | { phase: "blocked" | "reviewing"; problem: Problem };

function writable(model: ModelRead) {
  return model.effective_role === "edit" || model.effective_role === "admin";
}

type CaptureLifetime = () => () => boolean;

function useDraftTags(
  model: ModelRead,
  tags: TagRead[],
  auth: UseRequireAuthReturn,
  captureLifetime: CaptureLifetime,
) {
  const { createTag, deleteTag } = useTaxonomyCommands();
  const [deleteTagTarget, setDeleteTagTarget] = useState<TagRead | null>(null);
  const [deleteTagBusy, setDeleteTagBusy] = useState(false);
  const [editTags, setEditTags] = useState<string[]>([...model.tags]);
  const [tagInput, setTagInput] = useState("");

  function dismiss() {
    setDeleteTagTarget(null);
    setDeleteTagBusy(false);
  }

  function reset(snapshot: ModelRead) {
    setEditTags([...snapshot.tags]);
    setTagInput("");
    dismiss();
  }

  function editToggleTag(name: string) {
    const lower = name.toLowerCase();
    setEditTags((p) =>
      p.map((n) => n.toLowerCase()).includes(lower)
        ? p.filter((s) => s.toLowerCase() !== lower)
        : [...p, name],
    );
  }

  async function editCreateTag(name: string) {
    const trimmed = name.trim();
    if (!trimmed) return;
    const existing = tags.find((t) => t.name.toLowerCase() === trimmed.toLowerCase());
    if (existing) {
      if (!editTags.map((n) => n.toLowerCase()).includes(existing.name.toLowerCase())) {
        editToggleTag(existing.name);
      }
      return;
    }
    const isCurrent = captureLifetime();
    try {
      const t = await createTag({ name: trimmed });
      if (isCurrent()) setEditTags((p) => [...p, t.name]);
    } catch (e) {
      if (isCurrent()) toast.error(e);
    }
  }

  function editDeleteTag(tag: TagRead) {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    setDeleteTagTarget(tag);
  }

  async function confirmDeleteTag() {
    if (!deleteTagTarget) return;
    const tag = deleteTagTarget;
    const isCurrent = captureLifetime();
    setDeleteTagBusy(true);
    try {
      await deleteTag(tag.id);
      if (!isCurrent()) return;
      setEditTags((p) => p.filter((n) => n.toLowerCase() !== tag.name.toLowerCase()));
      toast.success(uiText('Tag "{value1}" deleted', { value1: String(tag.name) }));
    } catch (e) {
      if (isCurrent()) toast.error(e);
    } finally {
      if (isCurrent()) {
        setDeleteTagBusy(false);
        setDeleteTagTarget(null);
      }
    }
  }

  const editFilteredTags = useMemo(() => {
    const q = tagInput.toLowerCase().trim();
    const selectedNames = editTags.map((n) => n.toLowerCase());
    return tags.filter(
      (t) =>
        !selectedNames.includes(t.name.toLowerCase()) &&
        (q === "" || t.name.toLowerCase().includes(q)),
    );
  }, [tags, tagInput, editTags]);

  const editCanCreate =
    tagInput.trim().length > 0 &&
    !tags.find((t) => t.name.toLowerCase() === tagInput.trim().toLowerCase());

  return {
    dismiss,
    reset,
    fields: {
      tagInput,
      setTagInput,
      tags: editTags,
      setTags: setEditTags,
      toggleTag: editToggleTag,
      createTag: editCreateTag,
      deleteTag: editDeleteTag,
      filteredTags: editFilteredTags,
      canCreate: editCanCreate,
    },
    tagDeletion: {
      target: deleteTagTarget,
      close: () => setDeleteTagTarget(null),
      busy: deleteTagBusy,
      confirm: confirmDeleteTag,
    },
  };
}

function useModelDraft(
  model: ModelRead,
  tags: TagRead[],
  auth: UseRequireAuthReturn,
  allowRoot: boolean,
  captureLifetime: CaptureLifetime,
) {
  const tagEditor = useDraftTags(model, tags, auth, captureLifetime);
  const [mode, setMode] = useState<EditMode>("details");
  const [editBase, setEditBase] = useState(() => captureEditingBase(model));
  const addingSource = mode === "source";
  const addingDescription = mode === "description";
  const [editName, setEditName] = useState(model.name);
  const [editDescription, setEditDescription] = useState(model.description || "");
  const [editSourceUrl, setEditSourceUrl] = useState(model.source_url || "");
  const sourceUrlInvalid = editSourceUrl.trim() !== "" && !safeHttpUrl(editSourceUrl.trim());
  const [editCollection, setEditCollection] = useState(model.collection || "");
  const [editCollectionLabel, setEditCollectionLabel] = useState(model.collection_label);
  const [catOpen, setCatOpen] = useState(false);

  function replace(snapshot: ModelRead, next: EditMode = mode) {
    setMode(next);
    setEditBase(captureEditingBase(snapshot));
    setEditName(snapshot.name);
    setEditDescription(snapshot.description ?? "");
    setEditSourceUrl(snapshot.source_url ?? "");
    setEditCollection(snapshot.collection ?? "");
    setEditCollectionLabel(snapshot.collection_label);
    tagEditor.reset(snapshot);
    setCatOpen(false);
  }

  function confirmCover(saved: ModelRead, base: EditingBase) {
    if (isNextEditingVersion(saved, base))
      setEditBase((current) =>
        isSameEditingBase(current, base) ? captureEditingBase(saved) : current,
      );
  }

  const editReason = !editName.trim()
    ? uiText("Enter a name for this Model.")
    : addingSource && !safeHttpUrl(editSourceUrl.trim())
      ? uiText("Enter a source URL starting with http:// or https://.")
      : null;
  const invalidEdit = editReason !== null || (addingDescription && !editDescription.trim());

  function editPatch() {
    switch (mode) {
      case "name":
        return { name: editName.trim() };
      case "source":
        return { source_url: editSourceUrl.trim() };
      case "description":
        return { description: editDescription.trim() };
      case "details":
        return {
          name: editName.trim(),
          description: editDescription.trim() || null,
          source_url: editSourceUrl.trim() || null,
          collection: editCollection,
          tags: tagEditor.fields.tags,
        };
    }
  }

  const modelMetadataEditor: ModelMetaEditor = {
    collection: editCollection,
    collectionLabel: editCollectionLabel,
    setCollection: (path, label) => {
      setEditCollection(path);
      setEditCollectionLabel(label);
    },
    catOpen,
    setCatOpen,
    allowRoot,
    description: editDescription,
    setDescription: setEditDescription,
    sourceUrl: editSourceUrl,
    setSourceUrl: setEditSourceUrl,
    ...tagEditor.fields,
  };

  return {
    replace,
    confirmCover,
    editBase,
    editPatch,
    dismiss: tagEditor.dismiss,
    view: {
      mode,
      editName,
      setEditName,
      editReason,
      invalidEdit,
      sourceUrlInvalid,
      modelMetadataEditor,
      tagDeletion: tagEditor.tagDeletion,
    },
  };
}

function useModelReview(
  model: ModelRead,
  setModel: PublishModel,
  state: EditState,
  setState: (next: EditState) => void,
  captureLifetime: CaptureLifetime,
  replaceDraft: (latest: ModelRead) => void,
) {
  const client = useQueryClient();
  const active = state.phase === "saving" ? state.previous : state;
  const reviewedModel = active.phase === "reviewed" ? active.latest : null;

  async function reviewLatest() {
    if (state.phase !== "blocked") return;
    const isCurrent = captureLifetime();
    setState({ ...state, phase: "reviewing" });
    try {
      const latest = await getModel(model.id);
      if (!isCurrent()) return;
      const current = client.getQueryData(modelDetailOptions(model.id).queryKey);
      if (
        !current ||
        latest.id !== model.id ||
        !acceptsEditingSnapshot(current, latest, model.edit_epoch)
      ) {
        setState(state);
        return;
      }
      setState({
        phase: "reviewed",
        problem: state.problem,
        latest,
        publish: setModel,
        observedEpoch: model.edit_epoch,
      });
    } catch (error) {
      if (!isCurrent()) return;
      setState(state);
      toast.error(error);
    }
  }

  function keepDraft() {
    if (state.phase === "reviewed") setState({ phase: "blocked", problem: state.problem });
  }

  async function adoptReviewedVersion() {
    if (state.phase !== "reviewed") return;
    const isCurrent = captureLifetime();
    if ((await state.publish(state.latest)) && isCurrent()) replaceDraft(state.latest);
  }

  return {
    pending: state.phase === "reviewing",
    latest: reviewedModel,
    canRetry: reviewedModel !== null && writable(reviewedModel),
    load: reviewLatest,
    keepDraft,
    adopt: adoptReviewedVersion,
  };
}

export function useModelEdit(
  model: ModelRead,
  setModel: PublishModel,
  tags: TagRead[],
  auth: UseRequireAuthReturn,
  allowRoot: boolean,
) {
  const client = useQueryClient();
  const [state, setState] = useState<EditState>({ phase: "idle" });
  const [coverOpen, setCoverOpen] = useState(false);
  const canEditModel = writable(model);
  const open = state.phase !== "idle";
  const saving = state.phase === "saving";
  const active = saving ? state.previous : state;
  const editProblem = "problem" in active ? active.problem : null;
  const lifetime = useRef(0);
  useLayoutEffect(
    () => () => {
      lifetime.current += 1;
    },
    [canEditModel],
  );

  function captureLifetime() {
    const generation = lifetime.current;
    const session = getSessionVersion();
    return () => generation === lifetime.current && session === getSessionVersion();
  }

  const draft = useModelDraft(model, tags, auth, allowRoot, captureLifetime);

  function closeOverlays() {
    setCoverOpen(false);
    draft.dismiss();
  }

  if (!canEditModel && open) {
    setState({ phase: "idle" });
    closeOverlays();
  } else if (
    state.phase === "reviewed" &&
    !acceptsEditingSnapshot(model, state.latest, state.observedEpoch)
  ) {
    setState({ phase: "blocked", problem: state.problem });
  }

  function replaceDraft(snapshot: ModelRead, next?: EditMode) {
    lifetime.current += 1;
    draft.replace(snapshot, next);
    setCoverOpen(false);
    setState({ phase: "editing" });
  }

  const review = useModelReview(model, setModel, state, setState, captureLifetime, replaceDraft);

  function enterEdit(next: EditMode = "details") {
    if (!canEditModel || saving || (open && next === draft.view.mode)) return;
    replaceDraft(model, next);
  }

  function cancelEdit() {
    lifetime.current += 1;
    setState({ phase: "idle" });
    closeOverlays();
  }

  async function saveEdit() {
    if (
      draft.view.invalidEdit ||
      !canEditModel ||
      (state.phase !== "editing" && state.phase !== "reviewed")
    )
      return;
    if (state.phase === "reviewed" && !writable(state.latest)) return;
    const version = state.phase === "reviewed" ? state.latest : draft.editBase;
    const isCurrent = captureLifetime();
    setState({ phase: "saving", previous: state });
    try {
      const updated = await libraryWrite(client, savedEntry(client, "model"), () =>
        updateModel(model.id, draft.editPatch(), version),
      );
      if (!isCurrent()) return;
      const accepted = await setModel(updated);
      if (!isCurrent()) return;
      if (!accepted) {
        setState(state);
        return;
      }
      cancelEdit();
      toast.success(uiText("Model updated"));
    } catch (e) {
      if (!isCurrent()) return;
      if (e instanceof ApiError && e.status === 412) {
        setState({ phase: "blocked", problem: "conflict" });
      } else if (isUnknownOutcome(e)) {
        setState({ phase: "blocked", problem: "unconfirmed" });
      } else {
        setState(state);
        toast.error(e);
      }
    }
  }

  async function publishCover(saved: ModelRead, base: EditingBase) {
    const isCurrent = captureLifetime();
    if (!(await setModel(saved)) || !isCurrent()) return false;
    draft.confirmCover(saved, base);
    return true;
  }

  return {
    ...draft.view,
    open,
    canEditModel,
    saving,
    editProblem,
    enterEdit,
    cancelEdit,
    saveEdit,
    review,
    cover: {
      open: coverOpen,
      show: () => setCoverOpen(true),
      close: () => setCoverOpen(false),
      publish: publishCover,
    },
  };
}
