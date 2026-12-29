import { useEffect, useRef, useState } from "react";

import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";

const SEARCH_PAUSE_MS = 250;

/** The search of a shared collection, kept in the address and applied after a pause in typing. */
export function useSharedSearch() {
  const path = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  const search = params.get("q") ?? "";
  const [draft, setDraft] = useState(search);
  const pause = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (pause.current) clearTimeout(pause.current);
    },
    [],
  );
  function commit(value: string) {
    if (pause.current) clearTimeout(pause.current);
    const text = value.trim();
    router.replace(text ? `${path}?${new URLSearchParams({ q: text })}` : path);
  }
  return {
    search,
    draft,
    commit,
    type(value: string) {
      setDraft(value);
      if (pause.current) clearTimeout(pause.current);
      pause.current = setTimeout(() => commit(value), SEARCH_PAUSE_MS);
    },
    clear() {
      setDraft("");
      commit("");
    },
  };
}
