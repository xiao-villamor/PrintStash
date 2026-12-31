import { useEffect, useEffectEvent, useState } from "react";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";

/** Whether the view that sent a command is still open, and the command it is waiting for. */
export class CommandLifecycle {
  #live = true;
  #running: AbortController | null = null;

  isLive(): boolean {
    return this.#live;
  }

  isCurrent(session: number): boolean {
    return this.#live && session === getSessionVersion();
  }

  isBusy(): boolean {
    return this.#running !== null;
  }

  begin(): AbortController {
    if (this.#running) throw new Error("A command is already pending");
    this.#running = new AbortController();
    return this.#running;
  }

  owns(command: AbortController): boolean {
    return this.#running === command;
  }

  end(command: AbortController): boolean {
    if (this.#running !== command) return false;
    this.#running = null;
    return true;
  }

  abort(): void {
    this.#running?.abort();
    this.#running = null;
  }

  open(): void {
    this.#live = true;
  }

  close(): void {
    this.#live = false;
    this.abort();
  }
}

interface CommandLifecycleOptions {
  onSessionChange?: () => void;
  allowed?: boolean;
}

export function useCommandLifecycle({
  onSessionChange,
  allowed = true,
}: CommandLifecycleOptions = {}): CommandLifecycle {
  const [lifecycle] = useState(() => new CommandLifecycle());
  const sessionChanged = useEffectEvent(() => onSessionChange?.());
  useEffect(() => {
    lifecycle.open();
    if (!allowed) lifecycle.abort();
    const release = onAuthChange(() => {
      lifecycle.abort();
      sessionChanged();
    });
    return () => {
      release();
      lifecycle.close();
    };
  }, [lifecycle, allowed]);
  return lifecycle;
}
