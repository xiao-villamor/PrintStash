import { useState } from "react";
import { telegramFailure, type TelegramText } from "@/components/settings/telegram/text";
import { useUiLocale } from "@/lib/i18n";
import { useTelegramCommands } from "@/lib/queries/settings-telegram";
import { getSessionVersion } from "@/lib/session-transport";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";

/** A token on its way to the server. It is kept nowhere else and never read back. */
export function useTelegramToken(text: TelegramText, onSaved: () => void) {
  const locale = useUiLocale();
  const commands = useTelegramCommands();
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const lifecycle = useCommandLifecycle({
    onSessionChange: () => {
      setToken("");
      setError(null);
      setBusy(false);
    },
  });

  async function save() {
    if (busy) return;
    const session = getSessionVersion();
    setBusy(true);
    setError(null);
    try {
      await commands.save({ token: token.trim(), locale }, session);
      if (!lifecycle.isCurrent(session)) return;
      setToken("");
      onSaved();
    } catch (cause) {
      if (lifecycle.isCurrent(session)) setError(telegramFailure(text, cause));
    } finally {
      if (lifecycle.isCurrent(session)) setBusy(false);
    }
  }

  return {
    token,
    edit: (next: string) => {
      setToken(next);
      setError(null);
    },
    error,
    busy,
    save,
  };
}

export type TelegramTokenDraft = ReturnType<typeof useTelegramToken>;
