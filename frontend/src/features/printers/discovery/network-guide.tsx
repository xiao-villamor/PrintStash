import { NETWORK_GUIDE, discoveryText as t } from "./text";

/** Where to read how a container can hear the printers around it. */
export function NetworkGuide() {
  return (
    <a
      href={NETWORK_GUIDE}
      target="_blank"
      rel="noreferrer"
      className="underline underline-offset-2 hover:text-foreground"
    >
      {t("networkGuide")}
    </a>
  );
}
