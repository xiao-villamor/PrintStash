import { useEffect, useState } from "react";
import { QueryClient } from "@tanstack/react-query";

/** A cache for one page read without an account, dropped when the visitor leaves it. */
export function usePageQueryClient(): QueryClient {
  const [client] = useState(() => new QueryClient());
  useEffect(() => () => client.clear(), [client]);
  return client;
}
