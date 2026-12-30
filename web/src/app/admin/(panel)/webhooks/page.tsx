import type { Metadata } from "next";
import { WebhooksView } from "@/components/admin/lists";

export const metadata: Metadata = { title: "Webhooks" };
export default function Page() {
  return <WebhooksView />;
}
