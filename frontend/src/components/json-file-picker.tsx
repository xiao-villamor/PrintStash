import { useImperativeHandle, useRef, type Ref } from "react";

export interface JsonFilePickerHandle {
  open: () => void;
}

/** A hidden JSON file input that another control opens. */
export function JsonFilePicker({
  ref,
  label,
  onPick,
}: {
  ref: Ref<JsonFilePickerHandle>;
  label: string;
  onPick: (file: File) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  useImperativeHandle(ref, () => ({ open: () => input.current?.click() }), []);
  return (
    <input
      ref={input}
      type="file"
      accept=".json,application/json"
      className="sr-only"
      tabIndex={-1}
      aria-label={label}
      onChange={(event) => {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (file) onPick(file);
      }}
    />
  );
}
