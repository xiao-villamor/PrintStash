import { useRef, useState, type ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, MoreHorizontal } from "lucide-react";

import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { setInsightFeedback, type InsightFeedback } from "@/lib/api/insights";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { insightKeys } from "@/lib/queries/insights";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

// The shared menu row style used by every card and row menu.
import "./library-items.css";

export interface InsightMenuAction {
  label: string;
  onSelect: () => void;
  disabled?: boolean;
}

/**
 * One finding's actions behind a single menu button: the finding's own
 * actions first, then snooze, dismiss and the helpfulness rating.
 */
export function InsightActionsMenu({
  finding,
  subject,
  actions = [],
}: {
  finding: { id: number; opened_at: string; helpful: boolean | null };
  /** Names the finding in the button label, such as "Supports off". */
  subject: string;
  actions?: InsightMenuAction[];
}) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async ({
      feedback,
      authority,
    }: {
      feedback: InsightFeedback;
      authority: number;
    }) => {
      requireSessionVersion(authority);
      await setInsightFeedback(finding.id, feedback);
      requireSessionVersion(authority);
    },
    onSuccess: () => client.invalidateQueries({ queryKey: insightKeys }),
  });
  const choose = (run: () => void) => () => {
    setOpen(false);
    opener.current?.focus();
    run();
  };
  const submit = (feedback: InsightFeedback) =>
    mutation.mutate({ feedback, authority: getSessionVersion() });
  const item = (key: string, label: ReactNode, run: () => void, disabled = false) => (
    <button
      key={key}
      type="button"
      role="menuitem"
      className="library-card-menu-item"
      disabled={disabled || mutation.isPending}
      onClick={choose(run)}
    >
      {label}
    </button>
  );
  const rating = (helpful: boolean) => (
    <button
      key={String(helpful)}
      type="button"
      role="menuitemcheckbox"
      aria-checked={finding.helpful === helpful}
      className="library-card-menu-item"
      disabled={mutation.isPending}
      onClick={choose(() => submit({ opened_at: finding.opened_at, action: "rate", helpful }))}
    >
      <Check aria-hidden className={finding.helpful === helpful ? "size-4" : "size-4 opacity-0"} />
      {uiText(helpful ? "Helpful" : "Not helpful")}
    </button>
  );
  return (
    <div className="flex items-center justify-end gap-2">
      {mutation.isError && (
        <p role="alert" className="text-xs text-destructive">
          {userMessage(mutation.error)}
        </p>
      )}
      <DropdownMenu
        open={open}
        onOpenChange={setOpen}
        portal
        returnFocusRef={opener}
        aria-label={uiText("insights.actionsFor", { subject })}
        contentClassName="flex w-56 flex-col border border-border bg-popover p-1 text-popover-foreground shadow-lg"
        trigger={
          <Button
            ref={opener}
            data-menu-trigger
            type="button"
            variant="ghost"
            size="icon-sm"
            className="size-8"
            aria-haspopup="menu"
            aria-expanded={open}
            aria-label={uiText("insights.actionsFor", { subject })}
            onClick={() => setOpen((value) => !value)}
          >
            <MoreHorizontal aria-hidden className="size-4" />
          </Button>
        }
      >
        {actions.map((action) =>
          item(action.label, action.label, action.onSelect, action.disabled),
        )}
        {actions.length > 0 && <div role="separator" className="my-1 border-t" />}
        {item("snooze", uiText("Snooze for 7 days"), () =>
          submit({ opened_at: finding.opened_at, action: "snooze", days: 7 }),
        )}
        {item("dismiss", uiText("Dismiss"), () =>
          submit({ opened_at: finding.opened_at, action: "dismiss" }),
        )}
        <div role="separator" className="my-1 border-t" />
        {rating(true)}
        {rating(false)}
      </DropdownMenu>
    </div>
  );
}
