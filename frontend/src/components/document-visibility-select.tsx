import { inputClasses } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { DocumentVisibility } from "@/types";

function visibilityLabel(value: DocumentVisibility) {
  switch (value) {
    case "collection":
      return uiText("documents.collectionOnly");
    case "direct":
      return uiText("documents.direct");
    case "subtree":
      return uiText("documents.subtree");
  }
}

export function DocumentVisibilitySummary({ value }: { value: DocumentVisibility }) {
  return <p>{visibilityLabel(value)}</p>;
}

export function DocumentVisibilitySelect({
  label,
  value,
  onChange,
  disabled,
}: {
  label: string;
  value: DocumentVisibility;
  onChange: (choice: DocumentVisibility) => void;
  disabled: boolean;
}) {
  return (
    <label className="field-label flex min-w-0 flex-wrap items-center gap-2">
      {label}
      <select
        className={cn(inputClasses, "h-8 w-auto max-w-full text-sm")}
        value={value}
        disabled={disabled}
        onChange={(event) => {
          const choice = event.currentTarget.value;
          if (choice === "collection" || choice === "direct" || choice === "subtree")
            onChange(choice);
        }}
      >
        {(["collection", "direct", "subtree"] as const).map((choice) => (
          <option key={choice} value={choice}>
            {visibilityLabel(choice)}
          </option>
        ))}
      </select>
    </label>
  );
}
