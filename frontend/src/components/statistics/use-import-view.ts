import { useState } from "react";

import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";

/** The Import dashboard view, kept in the URL so Back and a reload respect it. */
export function useImportView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [visited, setVisited] = useState(false);

  function show(shown: boolean) {
    const target = new URLSearchParams(params);
    if (shown) target.set("view", "import");
    else target.delete("view");
    setVisited(true);
    router[shown ? "push" : "replace"](`${pathname}?${target}`, { resetScroll: false });
  }

  return {
    shown: params.get("view") === "import",
    visited,
    open: () => show(true),
    close: () => show(false),
  };
}
