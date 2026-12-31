import { useAuth } from "@/lib/auth-context";
import { useRequireAuth } from "@/lib/use-require-auth";
import type { CollectionRead } from "@/types";

export type LibraryReader = ReturnType<typeof useLibraryReader>;

/**
 * Who is browsing and what their account may do before any folder is considered.
 * `verifiedId` is the account whose Library location may be remembered; null
 * until it is verified.
 */
export function useLibraryReader() {
  const { isAuthenticated, showAuthRequiredToast } = useRequireAuth();
  const { user, verified, refresh } = useAuth();
  const isAdmin = !!user?.is_superuser;
  return {
    isAuthenticated,
    showAuthRequiredToast,
    isAdmin,
    verifiedId: verified === true ? (user?.id ?? null) : null,
    refreshAuth: refresh,
    canEdit: (collection: CollectionRead | null | undefined) =>
      isAdmin || collection?.effective_role === "edit" || collection?.effective_role === "admin",
    canAdminister: (collection: CollectionRead | null | undefined) =>
      isAdmin || collection?.effective_role === "admin",
  };
}
