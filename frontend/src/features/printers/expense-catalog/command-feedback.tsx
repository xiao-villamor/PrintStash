import { Button } from "@/components/ui/button";
import { parseApiError, userMessage } from "@/lib/errors";
import { catalogText } from "./text";

export function CommandFeedback({
  error,
  uncertain,
  retry,
}: {
  error: Error | null;
  uncertain: boolean;
  retry: () => void;
}) {
  if (uncertain)
    return (
      <div className="space-y-2 text-sm" role="alert">
        <p>{catalogText("unknownWrite")}</p>
        <Button type="button" variant="outline" onClick={retry}>
          {catalogText("retryWrite")}
        </Button>
      </div>
    );
  if (!error) return null;
  const { code, status } = parseApiError(error);
  const message =
    code === "expense_item_unavailable"
      ? catalogText("unavailable")
      : code === "expense_effective_date_conflict"
        ? catalogText("dateConflict")
        : code === "expense_item_changed"
          ? catalogText("revisionConflict")
          : code === "artifact_budget_pricing_invalid"
            ? catalogText("invalidPricing")
            : status === 422
              ? catalogText("validate")
              : userMessage(error);
  return (
    <p role="alert" className="text-sm text-destructive">
      {message}
    </p>
  );
}
