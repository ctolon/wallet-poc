/** Headers of the browser that travel on to the API besides the usual ones; the API decides which of them agents may pass on. */

/** They say who is asking, or belong to one connection. This server sets them itself or not at all. */
const NEVER = /^(authorization|cookie|host|connection|content-length|content-encoding|transfer-encoding|upgrade|te|trailer|expect|keep-alive|origin|referer|forwarded|x-api-key|x-user-id|x-user-groups|x-wallet-user|x-real-ip|x-forwarded-.*|proxy-.*|sec-.*)$/;

/** From names and patterns with a star, separated by commas or spaces. */
export function patternsOf(list: string): RegExp[] {
  return list.split(/[\s,]+/).filter(Boolean)
    .map((p) => new RegExp(`^${p.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replaceAll("*", ".*")}$`));
}

/** `list` holds names and patterns with a star, such as `x-tenant-id, x-corp-*`. */
export function passedOn(headers: Headers, list: string): [string, string][] {
  const patterns = patternsOf(list.toLowerCase());
  return [...headers].filter(([name]) => !NEVER.test(name) && patterns.some((p) => p.test(name)));
}
