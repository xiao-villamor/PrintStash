/** Whether assistants can connect: one administrator read, and the command that changes it. */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { captureEditingBase } from "@/lib/api/editing";
import { mcpAccessApi, type McpAccessChoice, type McpAccessRead } from "@/lib/api/mcp-access";
import { parseApiError } from "@/lib/errors";
import { mcpConnectionKey } from "@/lib/mcp-setup";
import { queryKeys } from "@/lib/query-client";
import { withSessionRequest } from "@/lib/session-transport";
import type { EditingBase } from "@/types/editing";

export const mcpAccessKey = ["settings", "mcp-access"] as const;

export function mcpAccessOptions() {
  return queryOptions({
    queryKey: mcpAccessKey,
    queryFn: ({ signal }) =>
      withSessionRequest((request) => mcpAccessApi.read({ signal: request.signal }), signal),
    retry: false,
  });
}

export function useMcpAccess(enabled: boolean) {
  const client = useQueryClient();
  const query = useQuery({ ...mcpAccessOptions(), enabled });
  const mutation = useMutation({
    retry: false,
    mutationFn: ({ choice, base }: { choice: McpAccessChoice; base: EditingBase }) =>
      withSessionRequest(async (request) => {
        const saved = await mcpAccessApi.save(choice, {
          signal: request.signal,
          base: captureEditingBase(base),
        });
        request.assertCurrent();
        await client.cancelQueries({ queryKey: mcpAccessKey, exact: true });
        request.assertCurrent();
        client.setQueryData<McpAccessRead>(mcpAccessKey, saved);
        void client.invalidateQueries({ queryKey: queryKeys.vaultConfig });
        await client.invalidateQueries({ queryKey: mcpConnectionKey });
        return saved;
      }),
    onError: (error) => {
      if (parseApiError(error).status === 412)
        void client.invalidateQueries({ queryKey: mcpAccessKey, exact: true });
    },
  });
  return { query, mutation };
}
