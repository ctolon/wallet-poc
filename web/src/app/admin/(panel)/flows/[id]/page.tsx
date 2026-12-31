import type { Metadata } from "next";
import { FlowView } from "@/components/admin/flows";

export const metadata: Metadata = { title: "Flow" };
export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  return <FlowView id={(await params).id} />;
}
