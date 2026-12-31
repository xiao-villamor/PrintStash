import { uiText } from "@/lib/locale";

export function MissingFact({ reading }: { reading: boolean }) {
  return (
    <span className="text-muted-foreground">
      {reading ? uiText("Reading file…") : uiText("Not in the file")}
    </span>
  );
}
