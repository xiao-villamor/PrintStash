import { useId, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Pencil } from "lucide-react";

import { OptionalFailureCategoryField } from "@/components/print-failure-category";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { RadioOption } from "@/components/ui/radio-option";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type {
  FailureCategory,
  PrintJobState,
  PrintReviewRead,
  PrintReviewWrite,
  PrintVerdict,
} from "@/types";
import { printReviewLabel, suggestedCause, suggestedVerdict } from "./presentation";
import { useReviewPrint } from "./queries";

interface Draft {
  verdict: PrintVerdict | null;
  category: FailureCategory | null;
}

function answerOf({ verdict, category }: Draft): PrintReviewWrite | null {
  if (verdict === null) return null;
  if (verdict === "good") return { verdict };
  return category === null ? { verdict } : { verdict, failure_category: category };
}

function sameAnswer(draft: Draft, saved: PrintReviewRead | null) {
  return (
    saved !== null &&
    draft.verdict === saved.verdict &&
    (draft.verdict === "good" || draft.category === saved.failure_category)
  );
}

function AnswerFields({
  draft,
  onChange,
  disabled,
}: {
  draft: Draft;
  onChange: (draft: Draft) => void;
  disabled: boolean;
}) {
  const name = useId();
  return (
    <fieldset disabled={disabled} className="space-y-4">
      <div
        role="radiogroup"
        aria-label={uiText("Did it come out well?")}
        className="grid grid-cols-2 gap-1"
      >
        <RadioOption
          name={name}
          checked={draft.verdict === "good"}
          onChange={() => onChange({ ...draft, verdict: "good" })}
        >
          {uiText("Yes")}
        </RadioOption>
        <RadioOption
          name={name}
          checked={draft.verdict === "bad"}
          onChange={() => onChange({ ...draft, verdict: "bad" })}
        >
          {uiText("No")}
        </RadioOption>
      </div>
      {draft.verdict === "bad" && (
        <OptionalFailureCategoryField
          value={draft.category}
          onChange={(category) => onChange({ ...draft, category })}
          disabled={disabled}
        />
      )}
    </fieldset>
  );
}

/**
 * "Did it come out well?" for a print that ended, and the answer once there is one.
 *
 * `prompt` asks with its two buttons in place, for the one print a view is about.
 * `compact` asks behind a single button, for a row among many.
 */
export function PrintReviewControl({
  job,
  modelId,
  variant,
}: {
  job: {
    id: number;
    state: PrintJobState;
    error?: string | null;
    review?: PrintReviewRead | null;
    can_review?: boolean;
    failure_category?: FailureCategory | null;
  };
  modelId: number | null;
  variant: "prompt" | "compact";
}) {
  const send = useReviewPrint(modelId);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const control = useRef<HTMLButtonElement>(null);
  const review = job.review ?? null;

  if (!job.can_review)
    return review && <p className="text-xs text-muted-foreground">{printReviewLabel(review)}</p>;

  async function save(answer: PrintReviewWrite | null) {
    if (saving) return;
    setSaving(true);
    try {
      await send(job.id, answer);
      flushSync(() => setDraft(null));
      control.current?.focus();
    } catch (error) {
      toast.error(error);
    } finally {
      setSaving(false);
    }
  }

  function edit(verdict: PrintVerdict | null) {
    setDraft({ verdict, category: suggestedCause(job) });
  }

  const answer = draft && answerOf(draft);
  return (
    <>
      {review ? (
        <Button
          className="h-auto min-h-6 max-w-full whitespace-normal py-0.5 text-left"
          size="xs"
          variant="outline"
          ref={control}
          aria-label={uiText("Edit answer: {answer}", { answer: printReviewLabel(review) })}
          onClick={() => edit(suggestedVerdict(job))}
        >
          {printReviewLabel(review)}
          <Pencil aria-hidden className="size-3" />
        </Button>
      ) : variant === "compact" ? (
        <Button
          ref={control}
          size="xs"
          variant="outline"
          onClick={() => edit(suggestedVerdict(job))}
        >
          {uiText("Did it come out well?")}
        </Button>
      ) : (
        <div
          role="group"
          aria-label={uiText("Did it come out well?")}
          className="flex flex-wrap items-center gap-2"
        >
          <span className="text-sm">{uiText("Did it come out well?")}</span>
          <Button
            ref={control}
            size="xs"
            variant="outline"
            loading={saving && draft === null}
            onClick={() => void save({ verdict: "good" })}
          >
            {uiText("Yes")}
          </Button>
          <Button size="xs" variant="outline" disabled={saving} onClick={() => edit("bad")}>
            {uiText("No")}
          </Button>
        </div>
      )}
      <Modal
        open={draft !== null}
        onClose={() => setDraft(null)}
        title={uiText("Did it come out well?")}
        dismissible={!saving}
        className="max-w-120"
        footer={
          <>
            {review && (
              <Button
                className="mr-auto"
                size="sm"
                variant="outline"
                disabled={saving}
                onClick={() => void save(null)}
              >
                {uiText("Remove answer")}
              </Button>
            )}
            <Button size="sm" variant="outline" disabled={saving} onClick={() => setDraft(null)}>
              {uiText("Cancel")}
            </Button>
            <Button
              size="sm"
              disabled={!answer || saving || (draft !== null && sameAnswer(draft, review))}
              loading={saving}
              onClick={() => answer && void save(answer)}
            >
              {uiText("Save")}
            </Button>
          </>
        }
      >
        {draft && <AnswerFields draft={draft} onChange={setDraft} disabled={saving} />}
      </Modal>
    </>
  );
}
