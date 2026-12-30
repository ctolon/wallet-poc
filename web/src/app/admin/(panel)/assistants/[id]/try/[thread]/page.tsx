import { TryView } from "@/components/admin/agents";

export default async function Page({ params }: { params: Promise<{ id: string; thread: string }> }) {
  const { id, thread } = await params;
  return <TryView id={id} threadId={thread} />;
}
