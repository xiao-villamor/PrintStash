"use client";

import { uiText } from "@/lib/locale";
import { useI18n, useUiLocale } from "@/lib/i18n";

import { useId, useMemo, useState } from "react";
import { FolderInput, Pencil, Plus, Tag, Trash2, X } from "lucide-react";
import { MultipartSet } from "@/components/ui/multipart-set";
import { CollectionNodeRead, TagRead } from "@/types";
import { CollectionEditReview } from "@/components/collection-edit-review";
import { CollectionPicker } from "@/components/collection-picker";
import { lookupCollectionById } from "@/lib/api/taxonomy";
import { FormField } from "@/components/ui/form-field";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { TrashConfirmModal } from "@/components/trash-impact";
import { useComboboxNav } from "@/lib/use-combobox-nav";
import { DURATION, useMountTransition } from "@/lib/overlay";

/** A new name, and the folder as it was when the name was typed. */
export interface CollectionRename {
  collection: CollectionNodeRead;
  name: string;
}

/**
 * Floating action bar shown when one or more models are selected in the grid.
 * Owns its own Move / Tag / Delete dialogs; the parent owns selection state and
 * the actual batch API calls (passed in as handlers).
 */
export function BatchToolbar({
  modelIds,
  multipartCount = 0,
  selectedCollections,
  tags,
  busy,
  canMoveToRoot = true,
  onMoveSelection,
  onRenameCollections,
  onApplyTags,
  onDeleteSelection,
  onGroupAsMultipart,
}: {
  modelIds: readonly number[];
  multipartCount?: number;
  /** The selected folders, as the grid loaded them. */
  selectedCollections: CollectionNodeRead[];
  tags: TagRead[];
  busy: boolean;
  canMoveToRoot?: boolean;
  /** target collection path; "" means move to root */
  onMoveSelection: (target: string, parentId: number | null) => void;
  onRenameCollections: (renames: CollectionRename[]) => Promise<number[]>;
  onApplyTags: (add: string[], remove: string[]) => void;
  onDeleteSelection: () => void;
  /** Offered for a plain selection of models; opens the multipart dialog with them. */
  onGroupAsMultipart?: () => void;
}) {
  useUiLocale();
  const { t } = useI18n();
  const modelCount = modelIds.length;
  const [moveOpen, setMoveOpen] = useState(false);
  const [tagOpen, setTagOpen] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameSession, setRenameSession] = useState(0);
  const [refusedRenames, setRefusedRenames] = useState<number[]>([]);
  const [deleteOpen, setDeleteOpen] = useState(false);
  // Must match the pill's `duration-fast` transition below.
  const count = modelCount + multipartCount + selectedCollections.length;
  const { mounted, state } = useMountTransition(count > 0, DURATION.fast);

  if (!mounted) return null;

  async function rename(renames: CollectionRename[]) {
    const sent = renames.map(({ collection }) => collection.id);
    if (selectedCollections.every((collection) => sent.includes(collection.id)))
      setRenameOpen(false);
    const refused = await onRenameCollections(renames);
    setRefusedRenames((current) => [...current.filter((id) => !sent.includes(id)), ...refused]);
    if (refused.length) setRenameOpen(true);
  }

  return (
    <>
      <div className="fixed inset-x-0 bottom-20 z-dropdown md:bottom-4 flex justify-center px-4 pointer-events-none">
        <div
          data-state={state}
          className="pointer-events-auto flex items-center gap-2 rounded-full border border-border bg-background/95 px-3 py-2 shadow-lg backdrop-blur transition-[opacity,translate] duration-fast ease-settle data-[state=closed]:translate-y-2 data-[state=closed]:opacity-0 motion-reduce:transition-opacity motion-reduce:data-[state=closed]:translate-y-0"
        >
          <span className="px-2 text-xs font-semibold text-foreground">
            {uiText("{value1} selected", { value1: String(count ?? "") })}
          </span>
          <div className="h-5 w-px bg-border" />
          {multipartCount === 0 && (
            <button
              type="button"
              onClick={() => setMoveOpen(true)}
              disabled={busy}
              className="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors disabled:opacity-50"
            >
              <FolderInput className="h-4 w-4 text-muted-foreground" />
              {uiText("Move")}
            </button>
          )}
          {multipartCount === 0 && modelCount > 0 && selectedCollections.length === 0 && (
            <button
              type="button"
              onClick={() => setTagOpen(true)}
              disabled={busy}
              className="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors disabled:opacity-50"
            >
              <Tag className="h-4 w-4 text-muted-foreground" />
              {uiText("Tag")}
            </button>
          )}
          {multipartCount === 0 &&
            modelCount > 0 &&
            selectedCollections.length === 0 &&
            onGroupAsMultipart && (
              <button
                type="button"
                onClick={onGroupAsMultipart}
                disabled={busy}
                className="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors disabled:opacity-50"
              >
                <MultipartSet className="h-4 w-4 text-muted-foreground" />
                {t("multipart.groupSelection")}
              </button>
            )}
          {multipartCount === 0 && selectedCollections.length > 0 && (
            <button
              type="button"
              onClick={() => {
                setRenameSession((session) => session + 1);
                setRenameOpen(true);
              }}
              disabled={busy}
              className="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors disabled:opacity-50"
            >
              <Pencil className="h-4 w-4 text-muted-foreground" />
              {uiText(" Rename")}
            </button>
          )}
          <div className="h-5 w-px bg-border" />
          <button
            type="button"
            onClick={() => setDeleteOpen(true)}
            disabled={busy}
            className="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-destructive hover:bg-destructive/10 transition-colors disabled:opacity-50"
          >
            <Trash2 className="h-4 w-4" />
            {uiText("Delete")}
          </button>
        </div>
      </div>

      <MoveDialog
        open={moveOpen}
        count={count}
        selectedCollections={selectedCollections}
        busy={busy}
        canMoveToRoot={canMoveToRoot}
        onClose={() => setMoveOpen(false)}
        onConfirm={(target, parentId) => {
          setMoveOpen(false);
          onMoveSelection(target, parentId);
        }}
      />

      {multipartCount === 0 && modelCount > 0 && selectedCollections.length === 0 && (
        <TagDialog
          open={tagOpen}
          count={count}
          tags={tags}
          busy={busy}
          onClose={() => setTagOpen(false)}
          onConfirm={(add, remove) => {
            setTagOpen(false);
            onApplyTags(add, remove);
          }}
        />
      )}

      <RenameCollectionsDialog
        key={renameSession}
        open={renameOpen}
        collections={selectedCollections}
        refused={refusedRenames}
        busy={busy}
        onClose={() => {
          setRenameOpen(false);
          setRefusedRenames([]);
        }}
        onConfirm={rename}
        onReviewed={(id) =>
          setRefusedRenames((current) => current.filter((refused) => refused !== id))
        }
      />

      <TrashConfirmModal
        modelIds={modelIds}
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        onConfirm={() => {
          setDeleteOpen(false);
          onDeleteSelection();
        }}
        title={uiText("items.deleteSelected", { value1: String(count), count: Number(count) })}
        description={
          multipartCount > 0
            ? uiText(
                modelCount > 0 || selectedCollections.length > 0
                  ? "multipart.mixedDeleteHelp"
                  : "multipart.deleteSelectedHelp",
              )
            : selectedCollections.length
              ? uiText(
                  "Folders can be restored from Trash. Their models and documents restore separately, to the Library root.",
                )
              : uiText("They move to trash and can be restored until purged.")
        }
        confirmLabel={uiText("Delete")}
        busy={busy}
      />
    </>
  );
}

function MoveDialog({
  open,
  count,
  selectedCollections,
  busy,
  canMoveToRoot,
  onClose,
  onConfirm,
}: {
  open: boolean;
  count: number;
  selectedCollections: CollectionNodeRead[];
  busy: boolean;
  canMoveToRoot: boolean;
  onClose: () => void;
  onConfirm: (target: string, parentId: number | null) => void;
}) {
  useUiLocale();
  // The destination's path, or "" for the root; its id is the new parent.
  const [target, setTarget] = useState<{ path: string; id: number | null } | null>(null);
  const blockedPaths = useMemo(
    () => selectedCollections.map((collection) => collection.path),
    [selectedCollections],
  );

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={uiText("items.move", { value1: String(count), count: Number(count) })}
      className="max-w-md"
      footer={
        <>
          {target === null && (
            <p id="move-here-reason" className="mr-auto self-center text-xs text-muted-foreground">
              {uiText("Choose a destination collection.")}
            </p>
          )}
          <Button variant="outline" type="button" onClick={onClose} disabled={busy}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="button"
            aria-describedby={target === null ? "move-here-reason" : undefined}
            onClick={() => {
              if (target === null) return;
              onConfirm(target.path, target.id);
            }}
            disabled={busy || target === null}
          >
            {uiText("Move here")}
          </Button>
        </>
      }
    >
      <CollectionPicker
        minRole="edit"
        selectedPath={target?.path ?? null}
        onSelect={(collection) =>
          setTarget(
            collection === null
              ? { path: "", id: null }
              : { path: collection.path, id: collection.id },
          )
        }
        noneLabel={canMoveToRoot ? uiText("None (root)") : undefined}
        excludePaths={blockedPaths}
        emptyLabel={uiText("No valid destinations")}
      />
    </Modal>
  );
}

function RenameCollectionsDialog({
  open,
  collections,
  refused,
  busy,
  onClose,
  onConfirm,
  onReviewed,
}: {
  open: boolean;
  collections: CollectionNodeRead[];
  refused: number[];
  busy: boolean;
  onClose: () => void;
  onConfirm: (renames: CollectionRename[]) => Promise<void>;
  onReviewed: (id: number) => void;
}) {
  useUiLocale();
  const [drafts, setDrafts] = useState<Record<number, CollectionRename>>({});
  const renames = collections.map(
    (collection) => drafts[collection.id] ?? { collection, name: collection.name },
  );
  const valid = renames.length > 0 && renames.every(({ name }) => name.trim());
  const draft = (collection: CollectionNodeRead, name: string) =>
    setDrafts((current) => ({ ...current, [collection.id]: { collection, name } }));

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={uiText("folders.rename", {
        value1: String(collections.length),
        count: Number(collections.length),
      })}
      className="max-w-md"
      footer={
        <>
          <Button variant="outline" type="button" onClick={onClose} disabled={busy}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="button"
            onClick={() => void onConfirm(renames)}
            disabled={busy || !valid || refused.length > 0}
          >
            {uiText("Rename")}
          </Button>
        </>
      }
    >
      <div className="max-h-72 space-y-4 overflow-y-auto pr-1">
        {renames.map(({ collection, name }) => (
          <div key={collection.id} className="space-y-2">
            <FormField label={collection.display_path}>
              <Input
                value={name}
                onChange={(event) => draft(collection, event.target.value)}
                maxLength={100}
              />
            </FormField>
            {refused.includes(collection.id) && (
              <CollectionEditReview
                busy={busy}
                read={async (signal) =>
                  (await lookupCollectionById(collection.id, { signal })).collection
                }
                text={(latest) => latest.name}
                draft={name}
                onKeepEditing={() => onReviewed(collection.id)}
                onUseLatest={(latest) => {
                  draft(latest, latest.name);
                  onReviewed(collection.id);
                }}
                onSaveDraft={(latest) => onConfirm([{ collection: latest, name }])}
              />
            )}
          </div>
        ))}
      </div>
    </Modal>
  );
}

function TagDialog({
  open,
  count,
  tags,
  busy,
  onClose,
  onConfirm,
}: {
  open: boolean;
  count: number;
  tags: TagRead[];
  busy: boolean;
  onClose: () => void;
  onConfirm: (add: string[], remove: string[]) => void;
}) {
  useUiLocale();
  const [add, setAdd] = useState<string[]>([]);
  const [remove, setRemove] = useState<string[]>([]);

  function reset() {
    setAdd([]);
    setRemove([]);
  }

  return (
    <Modal
      open={open}
      onClose={() => {
        reset();
        onClose();
      }}
      title={uiText("models.tag", { value1: String(count), count: Number(count) })}
      className="max-w-md"
      footer={
        <>
          {add.length === 0 && remove.length === 0 && (
            <p id="tag-apply-reason" className="mr-auto self-center text-xs text-muted-foreground">
              {uiText("Choose a tag to add or remove.")}
            </p>
          )}
          <Button
            variant="outline"
            type="button"
            onClick={() => {
              reset();
              onClose();
            }}
            disabled={busy}
          >
            {uiText("Cancel")}
          </Button>
          <Button
            type="button"
            onClick={() => {
              onConfirm(add, remove);
              reset();
            }}
            aria-describedby={
              add.length === 0 && remove.length === 0 ? "tag-apply-reason" : undefined
            }
            disabled={busy || (add.length === 0 && remove.length === 0)}
          >
            {uiText("Apply")}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <ChipEditor
          label={uiText("Add tags")}
          suggestions={tags}
          values={add}
          onChange={setAdd}
          accent="add"
        />
        <ChipEditor
          label={uiText("Remove tags")}
          suggestions={tags}
          values={remove}
          onChange={setRemove}
          accent="remove"
        />
      </div>
    </Modal>
  );
}

function ChipEditor({
  label,
  suggestions,
  values,
  onChange,
  accent,
}: {
  label: string;
  suggestions: TagRead[];
  values: string[];
  onChange: (next: string[]) => void;
  accent: "add" | "remove";
}) {
  useUiLocale();
  const [input, setInput] = useState("");
  const inputId = useId();
  const needle = input.trim().toLowerCase();
  const filtered = needle
    ? suggestions
        .filter((t) => t.name.toLowerCase().includes(needle) && !values.includes(t.name))
        .slice(0, 6)
    : [];
  const canCreate =
    accent === "add" &&
    needle.length > 0 &&
    !suggestions.some((t) => t.name.toLowerCase() === needle) &&
    !values.includes(input.trim());

  function commit(name: string) {
    const v = name.trim();
    if (v && !values.includes(v)) onChange([...values, v]);
    setInput("");
  }

  const items = [...filtered.map((t) => t.name), ...(canCreate ? [input.trim()] : [])];
  const nav = useComboboxNav(input ? items.length : 0, {
    onSelect: (i) => commit(items[i]),
    onCommitInput: () => {
      if (input.trim()) commit(input);
    },
  });

  const chipClasses =
    accent === "add" ? "bg-accent text-accent-foreground" : "bg-destructive/10 text-destructive";

  return (
    <FormField label={label} htmlFor={inputId}>
      <div className="relative">
        <Input
          id={inputId}
          value={input}
          onChange={(e) => {
            setInput(e.target.value);
            nav.setActiveIndex(-1);
          }}
          {...nav.inputProps}
          onKeyDown={(e) => {
            nav.inputProps.onKeyDown(e);
            if (e.defaultPrevented) return;
            if (e.key === "Backspace" && !input && values.length) {
              onChange(values.slice(0, -1));
            }
          }}
          placeholder={
            accent === "add"
              ? uiText("Search or create — press Enter")
              : uiText("Search tags — press Enter")
          }
        />
        {input && (filtered.length > 0 || canCreate) && (
          <div
            id={nav.listboxId}
            role="listbox"
            className="pop-in absolute left-0 right-0 top-full mt-1 z-dropdown bg-popover border border-border rounded-lg shadow-lg py-1 max-h-40 overflow-y-auto"
          >
            {filtered.map((t, i) => (
              <button
                key={t.id}
                id={nav.optionId(i)}
                role="option"
                aria-selected={i === nav.activeIndex}
                type="button"
                onClick={() => commit(t.name)}
                className={`w-full text-left px-3 py-1.5 text-xs text-muted-foreground hover:bg-muted flex justify-between gap-2 ${i === nav.activeIndex ? "bg-muted" : ""}`}
              >
                <span className="truncate">{t.name}</span>
                <span className="opacity-50">({t.model_count})</span>
              </button>
            ))}
            {canCreate && (
              <button
                type="button"
                id={nav.optionId(filtered.length)}
                role="option"
                aria-selected={filtered.length === nav.activeIndex}
                onClick={() => commit(input)}
                className={`w-full text-left px-3 py-1.5 text-xs text-primary hover:bg-muted flex items-center gap-2 ${filtered.length === nav.activeIndex ? "bg-muted" : ""}`}
              >
                <Plus className="h-3 w-3" />
                {uiText(' Create "')}
                {input.trim()}
                {uiText('"')}
              </button>
            )}
          </div>
        )}
      </div>
      {values.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mt-2">
          {values.map((name) => (
            <span
              key={name}
              className={`inline-flex items-center gap-1 pl-2 pr-1 py-0.5 rounded text-xs font-medium ${chipClasses}`}
            >
              {name}
              <button
                type="button"
                onClick={() => onChange(values.filter((v) => v !== name))}
                aria-label={uiText("Remove {value1}", { value1: String(name) })}
                className="h-3.5 w-3.5 rounded-sm flex items-center justify-center hover:bg-foreground/10"
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          ))}
        </div>
      )}
    </FormField>
  );
}
