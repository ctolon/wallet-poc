import "server-only";
import { getIronSession, type IronSession } from "iron-session";
import { cookies } from "next/headers";
import { config } from "./config";

export type UserSession = { userId: string; name?: string; groups?: string[]; startedAt: number; seenAt: number };
/** Staff use their own API key, so the audit log names the person and this server holds no admin rights. */
export type StaffSession = { apiKey: string; startedAt: number; seenAt: number };
export type LoginAttempt = { verifier: string; state: string; nonce: string };


async function open<T extends object>(name: string, sameSite: "lax" | "strict", ttl = config.sessionIdle): Promise<IronSession<T>> {
  const secure = config.siteUrl?.startsWith("https://") ?? false;
  return getIronSession<T>(await cookies(), {
    cookieName: secure ? `__Host-${name}` : name,
    password: config.sessionSecret,
    ttl,
    cookieOptions: { httpOnly: true, secure, sameSite, path: "/" },
  });
}

export const userSession = () => open<UserSession>("user", "lax");
export const staffSession = () => open<StaffSession>("staff", "strict");
export const loginAttempt = () => open<LoginAttempt>("login", "lax", 10 * 60);

const seconds = () => Math.floor(Date.now() / 1000);

export function begin<T extends { startedAt: number; seenAt: number }>(
  session: IronSession<T>,
  data: Omit<T, "startedAt" | "seenAt">,
): Promise<void> {
  Object.assign(session, data, { startedAt: seconds(), seenAt: seconds() });
  return session.save();
}

export function isOpen(session: { startedAt?: number }): boolean {
  return session.startedAt !== undefined && seconds() - session.startedAt < config.sessionLongest;
}

/** Only in route handlers: pages cannot set cookies. */
export async function renew(session: IronSession<{ startedAt: number; seenAt: number }>): Promise<void> {
  if (seconds() - (session.seenAt ?? 0) < config.sessionIdle / 6) return;
  session.seenAt = seconds();
  await session.save();
}
