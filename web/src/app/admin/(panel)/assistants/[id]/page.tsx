import { AgentView } from "@/components/admin/agents";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  return <AgentView id={(await params).id} />;
}
