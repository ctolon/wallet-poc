import { KnowledgeBaseView } from "@/components/admin/knowledge";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  return <KnowledgeBaseView id={(await params).id} />;
}
