import type { Metadata } from "next";
import { AgentsView } from "@/components/admin/agents";

export const metadata: Metadata = { title: "Assistants" };
export default function Page() {
  return <AgentsView />;
}
