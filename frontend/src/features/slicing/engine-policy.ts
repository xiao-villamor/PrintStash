import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { captureEditingBase } from "@/lib/api/editing";
import { readEngineSettings, switchEngine } from "@/lib/api/slicing-settings";
import {
  getSessionVersion,
  requireSessionVersion,
  withSessionRequest,
} from "@/lib/session-transport";
import type { EditingBase } from "@/types/editing";
import { catalogOptions, enginesOptions } from "./queries";

interface Change {
  id: string;
  enabled: boolean;
  base: EditingBase;
  session: number;
}

export function useEnginePolicy(userId: number, admin: boolean) {
  const client = useQueryClient();
  const key = ["settings", "slicing", userId] as const;
  const discovery = useQuery({ ...enginesOptions(), staleTime: 0 });
  const policy = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => withSessionRequest(({ signal }) => readEngineSettings(signal), signal),
    enabled: admin,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
  const change = useMutation({
    retry: false,
    mutationFn: ({ id, enabled, base, session }: Change) =>
      withSessionRequest(async (request) => {
        requireSessionVersion(session);
        const saved = await switchEngine(id, enabled, captureEditingBase(base), request.signal);
        request.assertCurrent();
        await client.cancelQueries({ queryKey: key, exact: true });
        request.assertCurrent();
        client.setQueryData(key, saved);
      }),
    onSettled: async (_saved, problem, { id, session }) => {
      if (getSessionVersion() !== session) return;
      await Promise.all([
        problem && client.invalidateQueries({ queryKey: key, exact: true }),
        client.invalidateQueries({ queryKey: enginesOptions().queryKey, exact: true }),
        client.invalidateQueries({ queryKey: catalogOptions(id).queryKey, exact: true }),
      ]);
    },
  });
  return { discovery, policy, change };
}
