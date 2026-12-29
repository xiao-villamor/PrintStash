import { useQuery } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useState } from "react";
import { instant } from "@/components/settings/settings-format";
import { telegramFailure, type TelegramText } from "@/components/settings/telegram/text";
import { useUiLocale } from "@/lib/i18n";
import { telegramPairingOptions, useTelegramCommands } from "@/lib/queries/settings-telegram";
import { getSessionVersion } from "@/lib/session-transport";
import type { TelegramChatKind, TelegramPairing } from "@/types/telegram";

type Request =
  | { phase: "creating" }
  | { phase: "failed"; reason: string }
  | { phase: "created"; pairing: TelegramPairing };

type PairingView =
  | { phase: "creating" }
  | { phase: "failed"; reason: string }
  | { phase: "waiting"; url: string; expiresAt: number; trouble: string | null }
  | { phase: "expired" }
  | { phase: "linked" };

/** One link for one chat, followed until somebody uses it or it expires. */
export function useTelegramPairing(kind: TelegramChatKind, text: TelegramText) {
  const locale = useUiLocale();
  const commands = useTelegramCommands();
  const [request, setRequest] = useState<Request>({ phase: "creating" });
  const { data: state, error } = useQuery(
    telegramPairingOptions(request.phase === "created" ? request.pairing.id : null),
  );

  function create() {
    const session = getSessionVersion();
    void commands.pair({ kind, locale }, session).then(
      (pairing) => setRequest({ phase: "created", pairing }),
      (cause: unknown) => {
        const disposed = cause instanceof DOMException && cause.name === "AbortError";
        if (!disposed && session === getSessionVersion())
          setRequest({ phase: "failed", reason: telegramFailure(text, cause) });
      },
    );
  }

  const start = useEffectEvent(create);
  useEffect(() => {
    const opened = window.setTimeout(() => start());
    return () => window.clearTimeout(opened);
  }, []);

  const linked = state === "linked";
  const announce = useEffectEvent(() => void commands.refresh());
  useEffect(() => {
    if (linked) announce();
  }, [linked]);

  function view(): PairingView {
    if (request.phase !== "created") return request;
    if (state === "linked" || state === "expired") return { phase: state };
    return {
      phase: "waiting",
      url: request.pairing.url,
      expiresAt: instant(request.pairing.expires_at).getTime(),
      trouble: error === null ? null : telegramFailure(text, error),
    };
  }

  return {
    view: view(),
    renew: () => {
      setRequest({ phase: "creating" });
      create();
    },
  };
}
