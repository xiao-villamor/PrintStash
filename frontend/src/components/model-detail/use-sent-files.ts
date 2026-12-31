import type { ComponentProps } from "react";
import { useQuery } from "@tanstack/react-query";

import type { SendToButtons } from "@/components/model-detail/send-to-buttons";
import { modelPrinterFilesOptions } from "@/features/library/model-detail";
import { useAuth } from "@/lib/auth-context";

/**
 * The Model's files already on the printers, for the send dialog.
 * Only administrators may read them; for anyone else there is nothing to ask or report.
 */
export function useSentFiles(
  modelId: number,
): Pick<ComponentProps<typeof SendToButtons>, "printerFiles" | "printerFilesUnavailable"> {
  const { user } = useAuth();
  const files = useQuery({
    ...modelPrinterFilesOptions(modelId),
    enabled: user?.is_superuser === true,
  });
  return {
    printerFiles: files.data ?? [],
    printerFilesUnavailable: files.isError
      ? {
          error: files.error,
          retry: () => void files.refetch(),
          retrying: files.isFetching,
        }
      : undefined,
  };
}
