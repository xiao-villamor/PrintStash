import { QueryClientProvider } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";

import { BedScreen } from "@/features/printers/bed/screen";
import { useSystemTheme } from "@/lib/theme";
import { usePageQueryClient } from "@/lib/use-page-query-client";

export default function PrinterBedRoute() {
  const { token = "" } = useParams({ strict: false });
  return <BedScope key={token} token={token} />;
}

function BedScope({ token }: { token: string }) {
  useSystemTheme();
  const client = usePageQueryClient();
  return (
    <QueryClientProvider client={client}>
      <BedScreen token={token} />
    </QueryClientProvider>
  );
}
