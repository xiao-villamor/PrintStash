import { useEffect, useState } from "react";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { BackupRestoreResult, LostCredential } from "@/lib/api/backup";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";

interface RestoredWithLoss {
  lost: LostCredential[];
  endSession: () => void;
}

/** What follows a finished restore: name the lost credentials, then sign in again. */
export function useRestoredSession() {
  const accountCurrent = useAccountGuard();
  const [restoredWithLoss, setRestoredWithLoss] = useState<RestoredWithLoss | null>(null);
  useEffect(() => restoredWithLoss?.endSession, [restoredWithLoss]);

  function accept(result: BackupRestoreResult, session: number, endSession: () => void) {
    toast.success(uiText("settings.backupRestoredFiles", { count: result.restored_files }));
    if (result.lost_credentials.length > 0) {
      setRestoredWithLoss({ lost: result.lost_credentials, endSession });
      return;
    }
    window.setTimeout(() => {
      endSession();
      if (accountCurrent(session)) window.location.reload();
    }, 800);
  }

  function acknowledge() {
    restoredWithLoss?.endSession();
    setRestoredWithLoss(null);
    window.location.reload();
  }

  return { accept, acknowledge, lost: restoredWithLoss?.lost ?? [] };
}
