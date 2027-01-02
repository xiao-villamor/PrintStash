import { useState } from "react";
import { inputClasses } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { SliceProfile } from "@/types/slicing";
import { activePlate, type PlateBook } from "./plate-book";
import { canRemove } from "./plate-state";
import { transferPart } from "./plate-edits";
import type { SliceText } from "./text";

interface Props {
  book: PlateBook;
  text: SliceText;
  disabled: boolean;
  profile: SliceProfile;
  onChange: (next: PlateBook) => void;
}

export function TransferPart({ book, text, disabled, profile, onChange }: Props) {
  const [refusal, setRefusal] = useState<{ book: PlateBook; number: number } | null>(null);
  if (book.plates.length < 2) return null;
  const allowed = canRemove(activePlate(book).history.present);
  const title = text(allowed ? "moveToPlate" : "keepOriginal");
  return (
    <div className="space-y-1 border-t p-2" title={title}>
      <select
        aria-label={text("moveToPlate")}
        value=""
        disabled={disabled || !allowed}
        className={cn(inputClasses, "h-8 truncate px-2 py-1")}
        onChange={(event) => {
          const number = Number(event.currentTarget.value);
          const next = transferPart(book, number, profile);
          if (next) {
            setRefusal(null);
            onChange(next);
          } else setRefusal({ book, number });
        }}
      >
        <option value="" disabled>
          {text("moveToPlate")}
        </option>
        {book.plates
          .filter((p) => p.number !== book.selected)
          .map(({ number }) => (
            <option value={number} key={number}>
              {text("plateNumber", { number })}
            </option>
          ))}
      </select>
      {refusal?.book === book && (
        <p className="text-sm text-destructive" role="alert">
          {text("cannotMove", { number: refusal.number })}
        </p>
      )}
    </div>
  );
}
