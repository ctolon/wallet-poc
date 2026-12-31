import type { Metadata } from "next";
import { FlowsView } from "@/components/admin/flows";

export const metadata: Metadata = { title: "Flows" };
export default function Page() {
  return <FlowsView />;
}
