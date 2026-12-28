import { useMutation } from "@tanstack/react-query";

import { exportDashboard } from "@/lib/api/dashboards";
import { saveJsonFile } from "@/lib/json-file";
import { toast } from "@/lib/toast";

export function useExportDashboard() {
  return useMutation({
    mutationFn: (source: number | "overview") => exportDashboard(source),
    onSuccess: (file) => saveJsonFile(file, file.name),
    onError: (error) => toast.error(error),
  });
}
