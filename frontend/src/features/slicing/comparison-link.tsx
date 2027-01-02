import { useId, useState } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { getSlice } from "@/lib/api/slicing";
import { ApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import type { SliceStatus } from "@/types/slicing";
import { previewable } from "./queries";
import type { SliceText } from "./text";

function previewLink(value: string) {
  let link: URL;
  try {
    link = new URL(value.trim(), window.location.origin);
  } catch {
    return null;
  }
  if (
    link.origin !== window.location.origin ||
    link.protocol !== window.location.protocol ||
    link.username ||
    link.password
  )
    return null;
  const model = /^\/models\/([1-9]\d*)\/?$/.exec(link.pathname)?.[1];
  const { searchParams } = link;
  const slice = searchParams.getAll("slice");
  const ids = searchParams.getAll("sliceId");
  const sources = searchParams.getAll("artifact");
  const id = ids[0];
  const source = sources[0];
  if (
    !model ||
    slice.length !== 1 ||
    slice[0] !== "1" ||
    ids.length !== 1 ||
    !id ||
    !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(id) ||
    sources.length > 1 ||
    (source !== undefined && !/^[1-9]\d*$/.test(source))
  )
    return null;
  return { id, model, source };
}

interface Props {
  text: SliceText;
  label: string;
  other: string;
  accept: (slice: SliceStatus) => void;
  cancel?: () => void;
}

export function ComparisonLink({ text, label, other, accept, cancel }: Props) {
  const id = useId();
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const lifecycle = useCommandLifecycle({ onSessionChange: () => setBusy(false) });

  async function submit() {
    if (lifecycle.isBusy()) return;
    const link = previewLink(value);
    if (!link) return setError(text("invalidPreviewLink"));
    if (link.id === other) return setError(text("differentSlice"));
    const request = lifecycle.begin();
    const session = getSessionVersion();
    const current = () => lifecycle.owns(request) && lifecycle.isCurrent(session);
    setBusy(true);
    setError(null);
    try {
      const status = await getSlice(link.id, request.signal);
      if (!current()) return;
      if (
        status.id !== link.id ||
        String(status.model_id) !== link.model ||
        (link.source !== undefined && String(status.source_file_id) !== link.source)
      )
        setError(text("invalidPreviewLink"));
      else if (!previewable(status)) setError(text("linkUnavailable"));
      else accept(status);
    } catch (reason) {
      if (current()) {
        setError(
          reason instanceof ApiError && reason.status === 403
            ? text("previewDenied")
            : userMessage(reason),
        );
      }
    } finally {
      if (lifecycle.end(request)) setBusy(false);
    }
  }

  return (
    <form
      className="min-w-0 space-y-1"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape" && cancel) {
          event.preventDefault();
          cancel();
        }
      }}
    >
      <label className="field-label block text-sm text-muted-foreground" htmlFor={id}>
        {label}
      </label>
      <div className="flex items-center gap-1">
        <Input
          id={id}
          autoFocus
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={text("previewLink")}
          className="min-w-0 flex-1"
          readOnly={busy}
          value={value}
          onChange={(event) => {
            setValue(event.target.value);
            setError(null);
          }}
          aria-invalid={Boolean(error)}
          aria-describedby={error ? `${id}-message` : undefined}
        />
        <Button type="submit" disabled={!value.trim()} loading={busy}>
          {text("usePreviewLink")}
        </Button>
        {cancel && (
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label={uiText("Cancel")}
            onClick={cancel}
          >
            <X className="size-4" />
          </Button>
        )}
      </div>
      {error && (
        <p id={`${id}-message`} role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </form>
  );
}
