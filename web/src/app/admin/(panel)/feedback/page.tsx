import type { Metadata } from "next";
import { FeedbackView } from "@/components/admin/lists";

export const metadata: Metadata = { title: "Feedback" };
export default function Page() {
  return <FeedbackView />;
}
