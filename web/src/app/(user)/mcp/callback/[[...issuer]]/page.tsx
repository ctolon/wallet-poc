import type { Metadata } from "next";
import { Connected } from "@/components/connections";

export const metadata: Metadata = { title: "Connecting" };
export default function Page() {
  return <Connected />;
}
