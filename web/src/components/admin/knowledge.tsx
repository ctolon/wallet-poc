"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { dateTime, number } from "@/lib/format";
import type { Doc, DocumentSource, FileInfo, KnowledgeBase, SearchHit } from "@/lib/types";
import { Badge, Button, Confirm, Dialog, Empty, Failure, Input, Notice, PageTitle, Skeleton } from "../ui";
import { groupsHint, groupsOf, PagedTable, staff, Table, usePages } from "./data";

export function KnowledgeBasesView() {
  const router = useRouter();
  const list = usePages<KnowledgeBase>("knowledge-bases");
  const [creating, setCreating] = useState(false);
  const create = useMutation({ mutationFn: (body: object) => staff<KnowledgeBase>("knowledge-bases", { method: "POST", body }), onSuccess: (kb) => router.push(`/admin/knowledge/${kb.id}`) });
  return (
    <>
      <PageTitle title="Knowledge bases" action={<Button look="primary" onClick={() => setCreating(true)}>Create knowledge base</Button>}>The documents the assistant bases its answers on.</PageTitle>
      <PagedTable query={list} label="Knowledge bases" id={(k) => k.id} empty={<Empty title="No knowledge bases yet">Create one and upload documents, then add its ID to the field <code className="font-mono text-sm">knowledge_base_ids</code> in the assistant’s settings.</Empty>} columns={[
        { head: "Name", cell: (k) => <Link href={`/admin/knowledge/${k.id}`} className="font-semibold text-brand underline underline-offset-4">{k.name}</Link> },
        { head: "Description", cell: (k) => k.description, className: "min-w-52" },
        { head: "Groups", cell: (k) => k.allowed_groups.join(", ") || "Everybody" },
        { head: "Created", cell: (k) => dateTime(k.created_at), className: "whitespace-nowrap" },
      ]} />
      <Sources />
      <Dialog open={creating} onClose={() => { setCreating(false); create.reset(); }} title="Create knowledge base">
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); create.mutate({ name: f.get("name"), description: f.get("description"), allowed_groups: groupsOf(f) }); }}>
          <Input label="Name" name="name" required maxLength={200} autoFocus />
          <Input label="Description" name="description" maxLength={2000} />
          <Input label="Groups" name="groups" hint={groupsHint} />
          {create.isError ? <Failure error={create.error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary" busy={create.isPending}>Create knowledge base</Button></div>
        </form>
      </Dialog>
    </>
  );
}

const SYNC = { new: ["neutral", "Not synced yet"], queued: ["neutral", "Waiting"], running: ["neutral", "Syncing"], ready: ["good", "Up to date"], failed: ["bad", "Failed"] } as const;

/** Places in the settings that knowledge bases follow. */
function Sources() {
  const client = useQueryClient();
  const list = useQuery({
    queryKey: ["staff", "document-sources"],
    queryFn: () => staff<{ data: DocumentSource[] }>("document-sources"),
    refetchInterval: (q) => (q.state.data?.data.some((s) => s.status === "queued" || s.status === "running") ? 2000 : false),
  });
  const sync = useMutation({ mutationFn: (name: string) => staff(`document-sources/${encodeURIComponent(name)}/sync`, { method: "POST" }), onSettled: () => client.invalidateQueries({ queryKey: ["staff", "document-sources"] }) });
  if (list.isError) return <Failure error={list.error} retry={() => list.refetch()} />;
  if (!list.data?.data.length) return null;
  return (
    <section className="mt-10 space-y-4">
      <h2 className="text-lg font-bold">Document sources</h2>
      {sync.isError ? <Failure error={sync.error} /> : null}
      <Table label="Document sources" rows={list.data.data} id={(s) => s.name} columns={[
        { head: "Source", cell: (s) => <><span className="font-medium">{s.name}</span><span className="block text-sm text-muted">{s.type ?? "no longer in the settings"}{s.every_minutes ? `, every ${s.every_minutes} minutes` : ""}</span></> },
        { head: "Status", cell: (s) => <><Badge tone={SYNC[s.status][0]}>{SYNC[s.status][1]}</Badge>{s.error ? <span className="mt-1 block text-sm text-bad" lang="en">{s.error}</span> : null}{s.problems.length ? <details className="mt-1 text-sm"><summary>{s.problems.length === 1 ? "1 file" : `${s.problems.length} files`} left out</summary><ul className="mt-1 space-y-1" lang="en">{s.problems.map((p) => <li key={p} className="break-all">{p}</li>)}</ul></details> : null}</>, className: "min-w-52" },
        { head: "Last sync", cell: (s) => (s.last_sync_at ? dateTime(s.last_sync_at) : ""), className: "whitespace-nowrap" },
        { head: "Added / changed / removed", right: true, cell: (s) => (s.last_sync_at ? `${s.counts.added ?? 0} / ${s.counts.updated ?? 0} / ${s.counts.removed ?? 0}` : "") },
        { head: "Actions", cell: (s) => (s.type ? <Button look="quiet" className="px-2.5" disabled={sync.isPending || s.status === "queued" || s.status === "running"} onClick={() => sync.mutate(s.name)}>Sync now</Button> : null) },
      ]} />
    </section>
  );
}

const STATE = { queued: ["neutral", "Queued"], running: ["neutral", "Processing"], ready: ["good", "Ready"], failed: ["bad", "Could not be processed"] } as const;

export function KnowledgeBaseView({ id }: { id: string }) {
  const client = useQueryClient();
  const router = useRouter();
  const picker = useRef<HTMLInputElement>(null);
  const [target, setTarget] = useState<Doc | "all" | null>(null);
  const base = useQuery({ queryKey: ["staff", "kb", id], queryFn: () => staff<KnowledgeBase>(`knowledge-bases/${id}`) });
  const documents = usePages<Doc>(`knowledge-bases/${id}/documents`, (rows) => rows.some((d) => d.status === "queued" || d.status === "running"));
  const refresh = () => client.invalidateQueries({ queryKey: ["staff", `knowledge-bases/${id}/documents`] });
  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      for (const file of files) {
        const body = new FormData();
        body.append("file", file);
        const stored = await staff<FileInfo>("files", { method: "POST", body });
        try {
          await staff(`knowledge-bases/${id}/documents`, { method: "POST", body: { file_id: stored.id } });
        } catch (error) {
          await staff(`files/${stored.id}`, { method: "DELETE" }).catch(() => {});
          throw error;
        }
      }
    },
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: async (what: Doc | "all") => {
      if (what === "all") return staff(`knowledge-bases/${id}`, { method: "DELETE" });
      await staff(`knowledge-bases/${id}/documents/${what.id}`, { method: "DELETE" });
      await staff(`files/${what.file_id}`, { method: "DELETE" }).catch(() => {}); // stays when another knowledge base uses it
    },
    onSuccess: (_, what) => {
      setTarget(null);
      if (what === "all") router.replace("/admin/knowledge");
      return what === "all" ? client.invalidateQueries({ queryKey: ["staff", "knowledge-bases"] }) : refresh();
    },
  });
  const reach = useMutation({ mutationFn: (allowed_groups: string[]) => staff<KnowledgeBase>(`knowledge-bases/${id}`, { method: "PATCH", body: { allowed_groups } }), onSuccess: (kb) => client.setQueryData(["staff", "kb", id], kb) });
  const reindex = useMutation({ mutationFn: () => staff(`knowledge-bases/${id}/reindex`, { method: "POST" }), onSettled: refresh });
  const search = useMutation({ mutationFn: (query: string) => staff<{ data: SearchHit[] }>(`knowledge-bases/${id}/search`, { method: "POST", body: { query, limit: 5 } }) });
  if (base.isError) return <Failure error={base.error} retry={() => base.refetch()} />;
  if (!base.data) return <Skeleton rows={8} />;
  return (
    <div className="space-y-10">
      <div>
        <PageTitle title={base.data.name} action={
          <div className="flex flex-wrap gap-2">
            <Button look="danger" onClick={() => setTarget("all")}>Delete knowledge base</Button>
            <Button busy={reindex.isPending} onClick={() => reindex.mutate()}>Index again</Button>
            <Button look="primary" busy={upload.isPending} onClick={() => picker.current?.click()}>Upload documents</Button>
          </div>}>
          {base.data.description ? <>{base.data.description}<br /></> : null}ID: <code className="font-mono text-sm select-all">{id}</code>
        </PageTitle>
        <input ref={picker} type="file" multiple hidden aria-label="Choose documents" onChange={(e) => { const files = [...(e.target.files ?? [])]; e.target.value = ""; if (files.length) upload.mutate(files); }} />
        {reindex.isError ? <div className="mb-4"><Failure error={reindex.error} /></div> : null}
        {upload.isError ? <div className="mb-4"><Failure error={upload.error} /></div> : null}
        <PagedTable query={documents} label="Documents" id={(d) => d.id} empty={<Empty title="No documents yet">Upload PDF, Word, Excel, PowerPoint, HTML, CSV or text files. Once processed, the assistant answers from them.</Empty>} columns={[
          { head: "File", cell: (d) => <><span className="font-medium break-all">{d.filename}</span>{d.source ? <span className="block text-sm text-muted">from the source {d.source}</span> : null}{d.error ? <span className="block text-sm text-bad" lang="en">{d.error}</span> : null}</>, className: "min-w-52" },
          { head: "Status", cell: (d) => <Badge tone={STATE[d.status][0]}>{STATE[d.status][1]}</Badge> },
          { head: "Chunks", right: true, cell: (d) => number(d.chunks) },
          { head: "Uploaded", cell: (d) => dateTime(d.created_at), className: "whitespace-nowrap" },
          { head: "Actions", cell: (d) => (d.source ? null : <Button look="quiet" className="px-2.5 text-bad" onClick={() => setTarget(d)}>Delete</Button>) },
        ]} />
      </div>
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); reach.mutate(groupsOf(new FormData(e.currentTarget))); }}>
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-60 flex-1"><Input key={base.data.allowed_groups.join()} label="Groups" name="groups" defaultValue={base.data.allowed_groups.join(", ")} aria-describedby="groups-hint" /></div>
          <Button type="submit" busy={reach.isPending}>Save groups</Button>
        </div>
        <p id="groups-hint" className="text-sm text-muted">{groupsHint}</p>
        {reach.isError ? <Failure error={reach.error} /> : null}
      </form>
      <section className="space-y-4">
        <h2 className="text-lg font-bold">Try the search</h2>
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); search.mutate(String(new FormData(e.currentTarget).get("query"))); }}>
          <div className="min-w-60 flex-1"><Input label="A user's question" name="query" required maxLength={2000} /></div>
          <Button type="submit" busy={search.isPending}>Search</Button>
        </form>
        {search.isError ? <Failure error={search.error} /> : null}
        {search.data ? search.data.data.length ? (
          <ol className="divide-y rounded-xl border">
            {search.data.data.map((h, i) => <li key={i} className="px-4 py-3"><p className="flex justify-between gap-3 font-semibold"><span className="break-all">{h.source}</span></p><p className="mt-1 line-clamp-5 whitespace-pre-line text-muted">{h.text}</p></li>)}
          </ol>
        ) : <Notice>No passage matches this question.</Notice> : null}
      </section>
      <Confirm open={!!target} onClose={() => { setTarget(null); remove.reset(); }} title={target === "all" ? "Delete the knowledge base?" : "Delete the document?"} action={target === "all" ? "Delete knowledge base" : "Delete document"} busy={remove.isPending} error={remove.error} onConfirm={() => target && remove.mutate(target)}>
        The assistant can no longer use {target === "all" ? `the documents in “${base.data.name}”` : `“${target?.filename}”`}.
      </Confirm>
    </div>
  );
}
