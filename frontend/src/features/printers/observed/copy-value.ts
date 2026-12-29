import { copyText } from "@/lib/clipboard";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";

/** Copy for the person who pressed the button, and say whether it worked. */
export async function copyValue(value: string): Promise<void> {
  try {
    await copyText(value);
    toast.success(uiText("Copied"));
  } catch {
    toast.error(uiText("Copy failed. Select the text and copy it manually."));
  }
}
