import type { Metadata } from "next";
import { KnowledgeBasesView } from "@/components/admin/knowledge";

export const metadata: Metadata = { title: "Knowledge bases" };
export default function Page() {
  return <KnowledgeBasesView />;
}
