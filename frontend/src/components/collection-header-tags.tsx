import { useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import { Tag, X } from "lucide-react";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { parseApiError, userMessage } from "@/lib/errors";
import { lookupCollectionById } from "@/lib/api/taxonomy";
import { CollectionEditReview } from "@/components/collection-edit-review";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { CollectionRead } from "@/types";

type TaggedCollection = Pick<CollectionRead, "id" | "tags" | "edit_epoch" | "edit_version">;
type TagChange = { action: "add" | "remove"; tag: string };

function sameTag(left: string, right: string) {
  return left.toLocaleLowerCase() === right.toLocaleLowerCase();
}

function applyChange(tags: string[], { action, tag }: TagChange): string[] {
  if (action === "remove") return tags.filter((value) => value !== tag);
  return tags.some((value) => sameTag(value, tag)) ? tags : [...tags, tag];
}

function useLeaveAfterPress(watching: boolean, leave: () => void): () => void {
  const pressed = useRef(false);
  const left = useRef(false);
  const latest = useRef(leave);
  useEffect(() => {
    latest.current = leave;
  });
  useEffect(() => {
    if (!watching) return;
    let ending: number | undefined;
    const press = () => {
      window.clearTimeout(ending);
      pressed.current = true;
    };
    const release = () => {
      window.clearTimeout(ending);
      ending = window.setTimeout(() => {
        pressed.current = false;
        if (left.current) latest.current();
        left.current = false;
      });
    };
    const presses = ["pointerdown", "mousedown"] as const;
    const releases = ["pointerup", "pointercancel", "mouseup"] as const;
    for (const name of presses) window.addEventListener(name, press, true);
    for (const name of releases) window.addEventListener(name, release, true);
    return () => {
      window.clearTimeout(ending);
      pressed.current = false;
      left.current = false;
      for (const name of presses) window.removeEventListener(name, press, true);
      for (const name of releases) window.removeEventListener(name, release, true);
    };
  }, [watching]);
  return () => {
    if (pressed.current) left.current = true;
    else latest.current();
  };
}

/** Collection tags use the existing captured collection command, with inline editing. */
export function CollectionHeaderTags({
  collection: incoming,
  canEdit,
  onSave,
}: {
  collection: TaggedCollection;
  canEdit: boolean;
  onSave: (tags: string[], base: TaggedCollection) => Promise<TaggedCollection>;
}) {
  useUiLocale();
  const [saved, setSaved] = useState(incoming);
  const { tags } = saved;
  const [seen, setSeen] = useState(incoming);
  if (seen !== incoming) {
    setSeen(incoming);
    setSaved(incoming);
  }
  const [session] = useState(getSessionVersion);
  const currentSession = useSyncExternalStore(onAuthChange, getSessionVersion);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refused, setRefused] = useState<TagChange | null>(null);
  const pending = useRef(false);
  const composing = useRef(false);
  const hintId = useId();
  const opener = useRef<HTMLButtonElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const active = session === currentSession;

  function cancel(restoreFocus = true) {
    if (pending.current) return;
    setEditing(false);
    setDraft("");
    setError(null);
    setRefused(null);
    if (restoreFocus) requestAnimationFrame(() => opener.current?.focus());
  }
  const leave = useLeaveAfterPress(editing, () => {
    if (!draft.trim() && !refused && document.activeElement !== field.current) cancel(false);
  });
  async function save(change: TagChange, base: TaggedCollection = saved) {
    if (pending.current || !canEdit || session !== getSessionVersion()) return;
    pending.current = true;
    setSaving(true);
    setError(null);
    try {
      const confirmed = await onSave(applyChange(base.tags, change), base);
      if (session === getSessionVersion()) {
        setSaved(confirmed);
        setRefused(null);
        if (change.action === "add") setDraft("");
        if (!editing) requestAnimationFrame(() => opener.current?.focus());
      }
    } catch (cause) {
      if (session !== getSessionVersion()) return;
      if (parseApiError(cause).status === 412) setRefused(change);
      else setError(userMessage(cause));
    } finally {
      pending.current = false;
      if (session === getSessionVersion()) setSaving(false);
    }
  }
  function add() {
    if (pending.current || composing.current || refused) return;
    const name = draft
      .trim()
      .toLowerCase()
      .replace(/^#+/, "")
      .replace(/\s+/g, "-")
      .replace(/[^\p{L}\p{N}_.-]/gu, "");
    if (!name) {
      setError(uiText("Type a tag name first."));
      return;
    }
    if (tags.some((tag) => sameTag(tag, name))) {
      setError(uiText("#{value1} is already on this collection.", { value1: name }));
      return;
    }
    void save({ action: "add", tag: name });
  }
  if (!active) return null;
  return (
    <>
      <div className="collection-header-tags" aria-label={uiText("Tags")}>
        {tags.map((tag) => (
          <span key={tag} className="collection-header-tag">
            <span className="text-muted-foreground" aria-hidden>
              #
            </span>
            <span className="min-w-0 truncate" title={tag}>
              {tag}
            </span>
            {canEdit && (
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                disabled={saving || refused !== null}
                aria-label={uiText("Remove tag {value1}", { value1: tag })}
                onClick={() => void save({ action: "remove", tag })}
              >
                <X aria-hidden className="h-3 w-3" />
              </Button>
            )}
          </span>
        ))}
        {canEdit &&
          (editing ? (
            <form
              onSubmit={(event) => {
                event.preventDefault();
                add();
              }}
              className="collection-header-tag-input"
            >
              <span aria-hidden>#</span>
              <Input
                ref={field}
                autoFocus
                aria-label={uiText("New tag")}
                aria-describedby={hintId}
                aria-invalid={Boolean(error)}
                placeholder={uiText("tag name")}
                maxLength={32}
                value={draft}
                readOnly={saving}
                aria-busy={saving}
                onCompositionStart={() => {
                  composing.current = true;
                }}
                onCompositionEnd={() => {
                  composing.current = false;
                }}
                onChange={(event) => {
                  setDraft(event.target.value);
                  setError(null);
                }}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing || composing.current) return;
                  if (event.key === "Enter" || event.key === ",") {
                    event.preventDefault();
                    add();
                  } else if (event.key === "Backspace" && !draft && tags.length) {
                    event.preventDefault();
                    if (!refused) void save({ action: "remove", tag: tags[tags.length - 1] });
                  } else if (event.key === "Escape") {
                    event.preventDefault();
                    event.stopPropagation();
                    cancel();
                  }
                }}
                onBlur={leave}
              />
            </form>
          ) : (
            <Button
              ref={opener}
              type="button"
              variant="outline"
              size="xs"
              disabled={saving}
              className="collection-add-tag"
              title={uiText("Add tag")}
              onClick={() => {
                setError(null);
                setEditing(true);
              }}
            >
              <Tag aria-hidden className="size-4 sm:hidden" />
              <span className="max-sm:sr-only">{uiText("Add tag")}</span>
            </Button>
          ))}
      </div>
      {(editing || error) && (
        <p
          id={hintId}
          role={error ? "alert" : "status"}
          className={`collection-tag-hint ${error ? "text-destructive" : "text-muted-foreground"}`}
        >
          {error ??
            uiText("Enter to add · Esc to cancel · Backspace on empty removes the last tag")}
        </p>
      )}
      {refused && (
        <div className="basis-full">
          <CollectionEditReview
            busy={saving}
            read={async (signal) => (await lookupCollectionById(saved.id, { signal })).collection}
            show={(latest) => (
              <p className="wrap-anywhere">
                {latest.tags.join(", ") || uiText("No tags assigned yet.")}
              </p>
            )}
            onUseLatest={(latest) => {
              setSaved(latest);
              cancel();
            }}
            onSaveDraft={(latest) => save(refused, latest)}
          />
        </div>
      )}
    </>
  );
}
