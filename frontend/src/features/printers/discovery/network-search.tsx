import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { PrinterDiscovery } from "@/lib/api/printer-discovery";

import { NetworkGuide } from "./network-guide";
import { RANGE_EXAMPLE, discoveryText as t } from "./text";

/** Ask every address of a range, always by hand: first which range, then again at will. */
export function NetworkSearch({
  discovery,
  busy,
  onSearch,
}: {
  discovery: PrinterDiscovery;
  busy: boolean;
  onSearch: (range?: string) => void;
}) {
  const { network_mode, own_range, suggested_range, settings } = discovery;
  const [typed, setTyped] = useState<string | null>(null);
  const range = typed ?? suggested_range ?? "";
  const known = [...new Set([own_range, ...settings.ranges])].filter((item) => item !== null);
  if (settings.probe_mode === "off")
    return <p className="text-xs text-muted-foreground">{t("probeOff")}</p>;
  if (known.length > 0)
    return (
      <div className="flex items-center justify-between gap-3">
        <p className="min-w-0 text-xs text-muted-foreground">
          {t("searchHint", { ranges: known.join(", ") })}
        </p>
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="shrink-0"
          disabled={busy}
          onClick={() => onSearch()}
        >
          {t("search")}
        </Button>
      </div>
    );
  return (
    <form
      className="space-y-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (range.trim() !== "" && !busy) onSearch(range.trim());
      }}
    >
      <p className="text-xs text-muted-foreground">
        {t(network_mode === "bridge" ? "bridge" : "askRange")}
        {network_mode === "bridge" && (
          <>
            {" "}
            <NetworkGuide />
          </>
        )}
      </p>
      <div className="flex items-center gap-2">
        <Input
          aria-label={t("range")}
          value={range}
          onChange={(event) => setTyped(event.target.value)}
          placeholder={RANGE_EXAMPLE}
          maxLength={18}
          className="min-w-0 flex-1"
        />
        <Button type="submit" variant="outline" disabled={busy || range.trim() === ""}>
          {t("search")}
        </Button>
      </div>
    </form>
  );
}
