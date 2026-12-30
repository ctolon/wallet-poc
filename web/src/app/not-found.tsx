import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto max-w-md px-5 py-24">
      <h1 className="text-3xl font-bold tracking-tight">Page not found</h1>
      <p className="mt-2 text-muted">The address may be mistyped, or the page is gone.</p>
      <Link href="/chat" className="mt-6 inline-block font-semibold text-brand underline underline-offset-4">Back to the chat</Link>
    </main>
  );
}
