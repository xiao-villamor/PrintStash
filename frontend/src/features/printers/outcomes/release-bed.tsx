import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import type { PrintJobRead, PrintVerdict } from "@/types";

/**
 * Free the bed of a finished print. The person has the part in hand at that moment,
 * so the same click can say how it came out.
 */
export function ReleaseBedActions({
  job,
  disabled,
  onRelease,
  onHold,
}: {
  job: PrintJobRead;
  disabled: boolean;
  onRelease: (verdict?: PrintVerdict) => void;
  onHold: () => void;
}) {
  const asks = job.can_review === true && !job.review;
  return (
    <>
      {asks && (
        <div role="group" aria-label={uiText("Did it come out well?")} className="contents">
          <Button size="sm" variant="outline" disabled={disabled} onClick={() => onRelease("good")}>
            {uiText("release.good")}
          </Button>
          <Button size="sm" variant="outline" disabled={disabled} onClick={() => onRelease("bad")}>
            {uiText("release.bad")}
          </Button>
        </div>
      )}
      <Button size="sm" variant="outline" disabled={disabled} onClick={() => onRelease()}>
        {uiText(asks ? "release.only" : "Release")}
      </Button>
      <Button size="sm" variant="outline" disabled={disabled} onClick={onHold}>
        {uiText("Hold")}
      </Button>
    </>
  );
}
