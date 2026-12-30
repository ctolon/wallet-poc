"use client";

import { Button } from "@/components/ui";

export default function ErrorPage({ reset }: { reset: () => void }) {
  return (
    <main className="mx-auto max-w-md px-5 py-24">
      <h1 className="text-3xl font-bold tracking-tight">This page could not be opened</h1>
      <p className="mt-2 mb-6 text-muted">Something unexpected went wrong. Actions you started are not affected.</p>
      <Button look="primary" onClick={reset}>Try again</Button>
    </main>
  );
}
