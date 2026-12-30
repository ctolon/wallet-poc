"use client";

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { LogOut, Menu, MessageSquarePlus, Pencil, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";
import { api, call } from "@/lib/api";
import { setDebug, useDebug } from "@/lib/debug";
import { when } from "@/lib/format";
import type { Page, Thread } from "@/lib/types";
import { Avatar, Button, Confirm, Dialog, Failure, IconButton, Input, Skeleton, Switch, ThemeButton } from "./ui";

export function useLogout(url: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => call<{ next: string }>(url, { method: "DELETE" }),
    onSuccess: ({ next }) => {
      client.clear();
      window.location.assign(next); // a full load, so nothing of this user stays in memory
    },
  });
}

export function UserShell({ name, children }: { name: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const debug = useDebug();
  const path = usePathname();
  const [shownAt, setShownAt] = useState(path);
  if (shownAt !== path) { // navigating closes the drawer
    setShownAt(path);
    setOpen(false);
  }
  return (
    <div className="flex h-dvh">
      <aside className="hidden w-72 shrink-0 border-r bg-panel md:block"><Sidebar name={name} /></aside>
      <Dialog open={open} onClose={() => setOpen(false)} title="Conversations" side><Sidebar name={name} /></Dialog>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center gap-1 border-b px-2 py-1 md:border-0 md:px-4 md:pt-2">
          <IconButton label="Open conversations" className="md:hidden" onClick={() => setOpen(true)}><Menu /></IconButton>
          <span className="flex-1 truncate font-bold"><span className="md:hidden">Wallet Assistant</span></span>
          {debug.possible ? <Switch label="Debug" on={debug.on} onChange={setDebug} /> : null}
          <Link href="/chat" aria-label="New chat" className="inline-grid md:hidden size-10 place-items-center rounded-lg text-muted hover:bg-hover"><MessageSquarePlus className="size-[18px]" aria-hidden /></Link>
        </div>
        {children}
      </div>
    </div>
  );
}

function Sidebar({ name }: { name: string }) {
  const logout = useLogout("/api/session");
  const path = usePathname();
  return (
    <div className="flex h-full min-h-0 flex-1 flex-col">
      <div className="space-y-3 p-3">
        <p className="hidden px-2 pt-1 text-lg font-bold tracking-tight md:block">Wallet Assistant</p>
        <Link href="/chat" className="flex min-h-10 items-center gap-2 rounded-lg border border-control/60 bg-raised px-3 font-semibold hover:bg-hover"><MessageSquarePlus className="size-4" aria-hidden />New chat</Link>
      </div>
      <Threads />
      <div className="border-t p-3">
        <Link href="/account" aria-current={path === "/account" ? "page" : undefined} className="flex min-h-10 items-center gap-2 rounded-lg px-3 hover:bg-hover aria-[current]:bg-tint aria-[current]:font-semibold"><ShieldCheck className="size-4" aria-hidden />My data</Link>
        <div className="mt-1 flex items-center pl-2">
          <span className="flex min-w-0 flex-1 items-center gap-2"><Avatar name={name} /><span className="truncate text-sm font-medium">{name}</span></span>
          <ThemeButton />
          <IconButton label="Log out" onClick={() => logout.mutate()} disabled={logout.isPending}><LogOut /></IconButton>
        </div>
        {logout.isError ? <Failure error={logout.error} /> : null}
      </div>
    </div>
  );
}

function Threads() {
  const path = usePathname();
  const router = useRouter();
  const client = useQueryClient();
  const [renaming, setRenaming] = useState<Thread | null>(null);
  const [deleting, setDeleting] = useState<Thread | null>(null);
  const list = useInfiniteQuery({
    queryKey: ["threads"],
    initialPageParam: "",
    queryFn: ({ pageParam }) => api<Page<Thread>>("user", `threads?limit=30${pageParam && `&cursor=${encodeURIComponent(pageParam)}`}`),
    getNextPageParam: (last) => last.next_cursor,
  });
  const refresh = () => client.invalidateQueries({ queryKey: ["threads"] });
  const rename = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) => api("user", `threads/${id}`, { method: "PATCH", body: { title } }),
    onSuccess: () => { setRenaming(null); return refresh(); },
  });
  const remove = useMutation({
    mutationFn: (id: string) => api("user", `threads/${id}`, { method: "DELETE" }),
    onSuccess: (_, id) => { setDeleting(null); if (path.endsWith(id)) router.replace("/chat"); return refresh(); },
  });
  const threads = list.data?.pages.flatMap((p) => p.data) ?? [];
  const groups = Map.groupBy(threads, (t) => when(t.created_at));
  return (
    <nav aria-label="Conversations" className="min-h-0 flex-1 overflow-y-auto px-3 pb-3">
      {list.isPending ? <div className="px-2"><Skeleton rows={5} /></div> : null}
      {list.isError ? <Failure error={list.error} retry={() => list.refetch()} /> : null}
      {list.isSuccess && !threads.length ? <p className="px-2 text-sm text-muted">Your conversations are listed here.</p> : null}
      {[...groups].map(([label, items]) => (
        <section key={label} className="mb-3">
          <h2 className="px-2 pt-2 pb-1 text-sm font-semibold text-muted">{label}</h2>
          <ul>
            {items.map((t) => {
              const current = path === `/chat/${t.id}`;
              const title = t.title || "Untitled chat";
              return (
                <li key={t.id} className={`group flex items-center rounded-lg ${current ? "bg-tint" : "hover:bg-hover"}`}>
                  <Link href={`/chat/${t.id}`} aria-current={current ? "page" : undefined} title={title} className="min-w-0 flex-1 truncate px-2 py-2 aria-[current]:font-semibold">{title}</Link>
                  <span className={`flex md:group-focus-within:flex md:group-hover:flex ${current ? "" : "md:hidden"}`}>
                    <IconButton label={`${title}: rename`} className="size-8" onClick={() => setRenaming(t)}><Pencil /></IconButton>
                    <IconButton label={`${title}: delete`} className="size-8" onClick={() => setDeleting(t)}><Trash2 /></IconButton>
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
      {list.hasNextPage ? <Button look="quiet" className="w-full" busy={list.isFetchingNextPage} onClick={() => list.fetchNextPage()}>Older conversations</Button> : null}

      <Dialog open={!!renaming} onClose={() => { setRenaming(null); rename.reset(); }} title="Rename the conversation">
        <form className="space-y-4" onSubmit={(e: FormEvent<HTMLFormElement>) => {
          e.preventDefault();
          const title = String(new FormData(e.currentTarget).get("title")).trim();
          if (renaming && title) rename.mutate({ id: renaming.id, title });
        }}>
          <Input label="Name of the conversation" name="title" defaultValue={renaming?.title ?? ""} maxLength={200} required autoFocus />
          {rename.isError ? <Failure error={rename.error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary" busy={rename.isPending}>Save the name</Button></div>
        </form>
      </Dialog>
      <Confirm open={!!deleting} onClose={() => { setDeleting(null); remove.reset(); }} title="Delete the conversation?" action="Delete the conversation" busy={remove.isPending} error={remove.error} onConfirm={() => deleting && remove.mutate(deleting.id)}>
        “{deleting?.title || "Untitled chat"}” and its messages are deleted for good. Actions that were done are not undone.
      </Confirm>
    </nav>
  );
}
