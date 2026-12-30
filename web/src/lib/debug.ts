"use client";

import { useSyncExternalStore } from "react";
import type { Area } from "./api";
import { useCapabilities } from "./media";

/** The debug view shows reasoning, tool calls and results. Without it people only see that the assistant is thinking.
 * Where the installation offers it, it is on until someone switches it off. */
const KEY = "debug";
const listeners = new Set<() => void>();
const subscribe = (tell: () => void) => {
  listeners.add(tell);
  window.addEventListener("storage", tell);
  return () => { listeners.delete(tell); window.removeEventListener("storage", tell); };
};

export function setDebug(on: boolean) {
  localStorage.setItem(KEY, String(on));
  listeners.forEach((tell) => tell());
}

/** `possible` says whether this installation offers it: features.debug of the API. */
export function useDebug(area: Area = "user"): { possible: boolean; on: boolean } {
  const wanted = useSyncExternalStore(subscribe, () => localStorage.getItem(KEY) !== "false", () => false);
  const possible = !!useCapabilities(area)?.debug;
  return { possible, on: possible && wanted };
}
