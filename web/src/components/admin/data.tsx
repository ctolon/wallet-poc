"use client";

import { useInfiniteQuery, type UseInfiniteQueryResult, type InfiniteData } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api } from "@/lib/api";
import type { Page } from "@/lib/types";
import { Button, Empty, Failure, Skeleton } from "../ui";

export const staff = <T,>(path: string, options?: Parameters<typeof api>[2]) => api<T>("staff", path, options);

type Pages<T> = UseInfiniteQueryResult<InfiniteData<Page<T>>>;
export function usePages<T>(path: string, busy?: (rows: T[]) => boolean): Pages<T> {
  return useInfiniteQuery({
    queryKey: ["staff", path],
    initialPageParam: "",
    queryFn: ({ pageParam }) => staff<Page<T>>(`${path}${path.includes("?") ? "&" : "?"}limit=50${pageParam && `&cursor=${encodeURIComponent(pageParam)}`}`),
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: (query) => (busy?.(query.state.data?.pages.flatMap((p) => p.data) ?? []) ? 2000 : false),
  });
}

export const groupsHint = "As the identity provider calls them, separated by commas. Empty: everybody.";
export const groupsOf = (form: FormData) => String(form.get("groups")).split(",").map((g) => g.trim()).filter(Boolean);

type Column<T> = { head: string; cell: (row: T) => ReactNode; right?: boolean; className?: string };
export function Table<T>({ rows, columns, id, label }: { rows: T[]; columns: Column<T>[]; id: (row: T) => string; label: string }) {
  return (
    <div className="overflow-x-auto rounded-xl border" role="region" aria-label={label} tabIndex={0}>
      <table className="w-full text-left">
        <thead className="bg-panel text-sm text-muted">
          <tr>{columns.map((c) => <th key={c.head} scope="col" className={`px-4 py-2 font-semibold whitespace-nowrap ${c.right ? "text-right" : ""}`}>{c.head}</th>)}</tr>
        </thead>
        <tbody className="divide-y">
          {rows.map((r) => (
            <tr key={id(r)} className="align-top hover:bg-panel">
              {columns.map((c) => <td key={c.head} className={`px-4 py-2.5 ${c.right ? "text-right tabular-nums" : ""} ${c.className ?? ""}`}>{c.cell(r)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PagedTable<T>({ query, empty, ...table }: { query: Pages<T>; empty: ReactNode; columns: Column<T>[]; id: (row: T) => string; label: string }) {
  if (query.isPending) return <Skeleton rows={6} />;
  if (query.isError) return <Failure error={query.error} retry={() => query.refetch()} />;
  const rows = query.data.pages.flatMap((p) => p.data);
  if (!rows.length) return typeof empty === "string" ? <Empty title={empty} /> : empty;
  return (
    <div className="space-y-4">
      <Table rows={rows} {...table} />
      {query.hasNextPage ? <Button busy={query.isFetchingNextPage} onClick={() => query.fetchNextPage()}>Show more</Button> : null}
    </div>
  );
}
