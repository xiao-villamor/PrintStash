import { useCallback, useLayoutEffect, useRef, useState } from "react";
import "./library-header.css";
import { Pencil } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { uiText } from "@/lib/locale";

/** Model and Collection headings share the same in-place name editor. */
export function InlineTitleEditor({
  title,
  fieldLabel,
  maxLength,
  saveBlocked = false,
  canEdit,
  open,
  value,
  busy,
  onOpen,
  onCancel,
  onValueChange,
  onSave,
}: {
  title: string;
  fieldLabel: string;
  maxLength?: number;
  saveBlocked?: boolean;
  canEdit: boolean;
  open: boolean;
  value: string;
  busy: boolean;
  onOpen: () => void;
  onCancel: () => void;
  onValueChange: (value: string) => void;
  onSave: () => Promise<void>;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const cancelled = useRef(false);
  const edit = useRef(0);
  const pending = useRef<number | null>(null);
  const restoreFocus = useRef(false);
  const [emptyError, setEmptyError] = useState(false);
  const focusInput = useCallback((input: HTMLInputElement | null) => {
    if (!input) return;
    edit.current += 1;
    cancelled.current = false;
    input.focus();
  }, []);
  useLayoutEffect(() => {
    if (!open && restoreFocus.current) {
      restoreFocus.current = false;
      trigger.current?.focus();
      // A compact record header can offer a single Edit action while the
      // keyboard still opens this inline editor directly via F2.
      if (document.activeElement !== trigger.current) heading.current?.focus();
    }
  }, [open]);

  async function commit(explicit = false) {
    const generation = edit.current;
    if (cancelled.current || pending.current === generation || busy || saveBlocked) return;
    if (!value.trim() && explicit) {
      restoreFocus.current = false;
      setEmptyError(true);
      return;
    }
    if (!value.trim() || value.trim() === title) {
      setEmptyError(false);
      onCancel();
      return;
    }
    pending.current = generation;
    try {
      await onSave();
    } finally {
      if (pending.current === generation) pending.current = null;
    }
  }

  return (
    <div className="library-collection-title flex min-w-0 items-center gap-1.5">
      <h1
        ref={heading}
        tabIndex={-1}
        className={`${open ? "invisible" : ""} min-w-0 break-words text-foreground`}
        onDoubleClick={canEdit && !open ? onOpen : undefined}
      >
        {title}
      </h1>
      {open && (
        <Input
          ref={focusInput}
          aria-label={fieldLabel}
          className="library-collection-name"
          value={value}
          maxLength={maxLength}
          readOnly={busy}
          aria-busy={busy}
          aria-invalid={emptyError || undefined}
          onChange={(event) => {
            setEmptyError(false);
            onValueChange(event.target.value);
          }}
          onBlur={() => {
            restoreFocus.current = false;
            void commit();
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Enter") {
              event.preventDefault();
              restoreFocus.current = true;
              void commit(true);
            } else if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              if (busy || pending.current === edit.current) return;
              cancelled.current = true;
              restoreFocus.current = true;
              setEmptyError(false);
              onCancel();
            }
          }}
        />
      )}
      {open && emptyError && (
        <span role="alert" className="shrink-0 text-xs text-destructive">
          {uiText("Enter a name.")}
        </span>
      )}
      {canEdit && (
        <Button
          ref={trigger}
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-hidden={open || undefined}
          tabIndex={open ? -1 : undefined}
          className={`${open ? "invisible" : ""} shrink-0 text-muted-foreground`}
          aria-label={uiText("Rename {value1}", { value1: title })}
          title={uiText("Rename (F2)")}
          onClick={onOpen}
        >
          <Pencil className="h-4 w-4" aria-hidden />
        </Button>
      )}
    </div>
  );
}
