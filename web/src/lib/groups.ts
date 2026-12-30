import { patternsOf } from "./headers";

/** They travel in the session cookie, and browsers keep 4 KB. */
const LONGEST = 2000;

/** The groups in a token: a list or words separated by spaces, at `claim`, or inside another claim at `a.b`. */
export function groupsOf(claims: Record<string, unknown> | undefined, claim: string | undefined, match: string): string[] | undefined {
  if (!claim) return undefined;
  const inside = claim.split(".").reduce<unknown>((at, key) => (at && typeof at === "object" ? (at as Record<string, unknown>)[key] : undefined), claims);
  const found = claims?.[claim] ?? inside;
  const names = typeof found === "string" ? found.split(/\s+/) : Array.isArray(found) ? found.filter((g) => typeof g === "string") : [];
  const patterns = patternsOf(match);
  const groups = [...new Set(names)].filter((g) => /^[^,*\p{Cc}]{1,200}$/u.test(g) && patterns.some((p) => p.test(g)));
  if (encodeURIComponent(groups.join(",")).length > LONGEST) {
    console.error(`a user is in too many groups for the session cookie; choose the ones that count with OIDC_GROUPS_MATCH`);
    return [];
  }
  return groups;
}
