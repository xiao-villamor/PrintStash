import { useFeatureText, type FeatureText } from "@/lib/feature-text";
import type english from "./messages/en.json";

type LostCredentialMessage = keyof typeof english;

const loaders = import.meta.glob<Record<LostCredentialMessage, string>>("./messages/*.json", {
  import: "default",
});

/** What a restore says about the credentials its backup did not bring. */
export function useLostCredentialsText(): FeatureText<LostCredentialMessage> | null {
  return useFeatureText("lost-credentials", loaders);
}
