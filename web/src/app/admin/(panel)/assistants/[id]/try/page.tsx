import { TryView } from "@/components/admin/agents";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  return <TryView id={(await params).id} />;
}
