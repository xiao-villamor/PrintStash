import { useEffect } from "react";
import { followInventory } from "@/lib/events";
import { useQueryClient } from "@tanstack/react-query";
import { refreshInventory } from "./queries";
export function useInventoryUpdates() {
  const client = useQueryClient();
  useEffect(
    () =>
      followInventory(() => {
        void refreshInventory(client);
      }),
    [client],
  );
}
