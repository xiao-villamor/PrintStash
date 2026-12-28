import { Upload } from "lucide-react";
import { useId, useRef, useState } from "react";

import { JsonFilePicker, type JsonFilePickerHandle } from "@/components/json-file-picker";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { inputClasses } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

export function ImportDashboardSource({
  busy,
  error,
  onLoad,
  onCancel,
}: {
  busy: boolean;
  error: string | null;
  onLoad: (source: File | string) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const picker = useRef<JsonFilePickerHandle>(null);
  const [dragging, setDragging] = useState(false);
  const [text, setText] = useState("");
  return (
    <form
      className="grid gap-6 @min-[54rem]/page:grid-cols-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (text.trim() && !busy) onLoad(text);
      }}
    >
      {error && (
        <p role="alert" className="text-sm text-destructive @min-[54rem]/page:col-span-2">
          {error}
        </p>
      )}
      <div
        onDragEnter={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragOver={(event) => event.preventDefault()}
        onDragLeave={(event) => {
          const { currentTarget, relatedTarget } = event;
          if (!(relatedTarget instanceof Node && currentTarget.contains(relatedTarget)))
            setDragging(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          const file = event.dataTransfer.files[0];
          if (file && !busy) onLoad(file);
        }}
      >
        <JsonFilePicker ref={picker} label={uiText("dashboards.importFile")} onPick={onLoad} />
        <Button
          type="button"
          variant="ghost"
          disabled={busy}
          aria-busy={busy}
          onClick={() => picker.current?.open()}
          className={cn(
            "h-full min-h-36 w-full flex-col gap-1 rounded-lg border border-dashed px-4 py-6 text-center whitespace-normal hover:border-primary hover:bg-muted",
            dragging ? "border-primary bg-accent" : "border-border-strong bg-card",
          )}
        >
          <Upload aria-hidden className="mb-1 size-5 text-muted-foreground" />
          <span className="text-sm font-medium">{uiText("dashboards.importUpload")}</span>
          <span className="text-sm font-normal text-muted-foreground">
            {uiText("dashboards.importDrop")}
          </span>
        </Button>
      </div>
      <div className="space-y-4">
        <FormField label={uiText("dashboards.importPaste")} htmlFor={id}>
          <textarea
            id={id}
            spellCheck={false}
            value={text}
            onChange={(event) => setText(event.target.value)}
            className={cn(
              inputClasses,
              "h-auto min-h-40 resize-y @min-[54rem]/page:min-h-72 py-2 font-mono text-xs leading-relaxed",
            )}
          />
        </FormField>
        <div className="flex flex-wrap gap-2">
          <Button
            type="submit"
            className="pointer-coarse:h-11"
            loading={busy}
            disabled={!text.trim()}
          >
            {uiText("dashboards.importLoad")}
          </Button>
          <Button
            type="button"
            variant="outline"
            className="pointer-coarse:h-11"
            onClick={onCancel}
          >
            {uiText("Cancel")}
          </Button>
        </div>
      </div>
    </form>
  );
}
