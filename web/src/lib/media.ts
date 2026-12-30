import { useQuery } from "@tanstack/react-query";
import { api, BASE, type Area } from "./api";
import type { Capabilities } from "./types";

/** What this installation offers besides text; nothing until it is known. */
export function useCapabilities(area: Area): Capabilities | undefined {
  return useQuery({ queryKey: ["capabilities", area], queryFn: () => api<Capabilities>(area, "capabilities"), staleTime: Infinity }).data;
}

export const imageUrl = (area: Area, id: string) => `${BASE[area]}images/${encodeURIComponent(id)}`;

/** A name with the ending that speech services look at, such as speech.webm for audio/webm;codecs=opus. */
export function fileName(type: string): string {
  const kind = type.split(";")[0]?.split("/")[1] ?? "";
  return `speech.${{ mpeg: "mp3", mp4: "m4a", "x-m4a": "m4a" }[kind] ?? (kind || "webm")}`;
}

/** Markdown read aloud would spell out its signs. */
export function spoken(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?(```|$)/g, " ")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^[ \t|:-]+$/gm, "")
    .replace(/^[ \t]*(#{1,6}|[-*+]|>)[ \t]+/gm, "")
    .replace(/[*_`|~]+/g, " ")
    .replace(/[ \t]+/g, " ")
    .trim();
}
