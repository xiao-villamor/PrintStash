import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import {
  bindLabPrinter,
  changeLabTrust,
  inviteLab,
  listRemoteLabs,
  type LabPrinter,
} from "@/lib/api/connect";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { refreshFleet } from "./queries";

type LabCommand = { site: string } & (
  | { kind: "invite"; receive: (invitation: string) => void }
  | { kind: "approve" | "revoke"; fingerprint: string }
  | { kind: "bind"; fingerprint: string; printer: LabPrinter }
);

export function useRemoteLabs(userId: number) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const client = useQueryClient();
  const queryKey = ["connect", "sites", userId, session] as const;
  const labs = useQuery({
    queryKey,
    queryFn: ({ signal }) => listRemoteLabs(signal),
    retry: false,
    gcTime: 0,
    refetchInterval: (query) => (query.state.data?.enabled ? 5000 : false),
  });
  const command = useMutation({
    networkMode: "always",
    retry: false,
    gcTime: 0,
    mutationFn: async (action: LabCommand) => {
      requireSessionVersion(session);
      if (action.kind === "invite") {
        // Only the open dialog receives the one-time pairing secret. Returning
        // it from a mutation would also persist it in the shared mutation cache.
        const { invitation } = await inviteLab(action.site);
        requireSessionVersion(session);
        action.receive(invitation);
      } else if (action.kind === "bind") {
        await bindLabPrinter(action.site, action.fingerprint, action.printer);
      } else {
        await changeLabTrust(action.site, action.kind, action.fingerprint);
      }
    },
    onSettled: async () => {
      if (session !== getSessionVersion()) return;
      refreshFleet(client, session);
      await client.invalidateQueries({ queryKey });
    },
  });
  return { labs, command, session };
}
