import type { Metadata } from "next";
import { Privacy } from "@/components/privacy";

export const metadata: Metadata = { title: "My data" };
export default function Page() {
  return <Privacy />;
}
