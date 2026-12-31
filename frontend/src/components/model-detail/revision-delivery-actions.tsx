import { Button } from "@/components/ui/button";
import { warmImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import { sendDialog } from "./send-dialog-loader";

/** The print entry shared by Overview and Print. */
export function RevisionDeliveryActions({
  secondary = false,
  className,
  onSend,
}: {
  secondary?: boolean;
  className?: string;
  onSend: () => void;
}) {
  const warm = () => warmImport(sendDialog.load);
  return (
    <Button
      size="sm"
      variant={secondary ? "outline" : "default"}
      className={className}
      onPointerEnter={warm}
      onFocus={warm}
      onClick={onSend}
    >
      {uiText("modelDetail.preparePrint")}
    </Button>
  );
}
