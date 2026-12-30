import { useParams } from "@tanstack/react-router";

import { BedScreen } from "@/features/printers/bed/screen";
import NotFound from "./not-found";

export default function PrinterBedRoute() {
  const { id } = useParams({ strict: false });
  if (!id || !/^[1-9]\d*$/.test(id)) return <NotFound />;
  return <BedScreen printerId={Number(id)} />;
}
