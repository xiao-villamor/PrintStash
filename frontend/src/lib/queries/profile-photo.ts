import { useMutation, useQueryClient } from "@tanstack/react-query";
import { saveProfilePhoto } from "@/lib/api/auth";
import { useAuth } from "@/lib/auth-context";
import { accountKeys } from "@/lib/queries/settings-account";
import { requireSessionVersion } from "@/lib/session-transport";

export function useProfilePhoto(userId: number) {
  const { refresh } = useAuth();
  const client = useQueryClient();
  return useMutation({
    gcTime: 0,
    retry: false,
    networkMode: "always",
    mutationFn: async ({ file, session }: { file: File | null; session: number }) => {
      requireSessionVersion(session);
      await saveProfilePhoto(file);
      requireSessionVersion(session);
      await refresh();
      requireSessionVersion(session);
      await client.invalidateQueries({ queryKey: accountKeys.users(userId) });
    },
  });
}
