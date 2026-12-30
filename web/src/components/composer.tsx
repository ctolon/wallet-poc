"use client";

import { ArrowUp, ImagePlus, Mic, Square, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { api, ApiError, type Area } from "@/lib/api";
import { fileName, imageUrl, useCapabilities } from "@/lib/media";
import type { ImageInfo } from "@/lib/types";
import { Failure, IconButton } from "./ui";

export type Draft = { text: string; images: ImageInfo[] };
type Props = { area: Area; onSend: (draft: Draft) => Promise<boolean>; onStop?: () => void; busy?: boolean; blocked?: string; autoFocus?: boolean };

export function Composer({ area, onSend, onStop, busy, blocked, autoFocus }: Props) {
  const can = useCapabilities(area);
  const [text, setText] = useState("");
  const [images, setImages] = useState<ImageInfo[]>([]);
  const [uploading, setUploading] = useState(0);
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<unknown>(null);
  const picker = useRef<HTMLInputElement>(null);
  const said = useCallback((words: string) => setText((now) => (now.trim() ? `${now.trimEnd()} ${words}` : words)), []);
  const recorder = useRecorder(area, said, setProblem);
  const ready = (!!text.trim() || !!images.length) && !uploading && !busy && !blocked && !sending && !recorder.state;

  const attach = async (files: Iterable<File>) => {
    if (!can?.images) return;
    const chosen = [...files].filter((f) => f.type.startsWith("image/"));
    setProblem(null);
    setUploading((n) => n + chosen.length);
    await Promise.all(chosen.map(async (file) => {
      const body = new FormData();
      body.set("file", file);
      try {
        const image = await api<ImageInfo>(area, "images", { method: "POST", body });
        setImages((now) => [...now, image]);
      } catch (error) { setProblem(error); } finally { setUploading((n) => n - 1); }
    }));
  };
  const submit = async () => {
    if (!ready) return;
    const draft = { text: text.trim(), images };
    setText("");
    setImages([]);
    setSending(true);
    const ok = await onSend(draft);
    setSending(false);
    if (ok) return;
    setText((now) => now || draft.text); // nothing the user wrote is lost
    setImages((now) => (now.length ? now : draft.images));
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || matchMedia("(pointer: coarse)").matches) return;
    e.preventDefault();
    void submit();
  };
  return (
    <div className="space-y-2">
      {problem ? <Failure error={problem} /> : null}
      <form
        onSubmit={(e) => { e.preventDefault(); void submit(); }}
        onDragOver={(e) => { if (can?.images) e.preventDefault(); }}
        onDrop={(e) => { if (can?.images) { e.preventDefault(); void attach(e.dataTransfer.files); } }}
        className="rounded-2xl border border-control bg-raised p-2 shadow-card focus-within:outline-2 focus-within:outline-offset-1 focus-within:outline-brand"
      >
        {images.length || uploading ? (
          <ul className="flex flex-wrap gap-2 px-1 pt-1 pb-2" aria-label="Images of this message">
            {images.map((image, i) => (
              <li key={image.id} className="relative">
                {/* eslint-disable-next-line @next/next/no-img-element -- private, and small already */}
                <img src={imageUrl(area, image.id)} alt={`Image ${i + 1}`} className="size-16 rounded-lg border object-cover" />
                <button type="button" aria-label={`Remove image ${i + 1}`} title="Remove" className="absolute -top-2 -right-2 grid size-6 place-items-center rounded-full border border-control bg-raised hover:bg-hover" onClick={() => setImages((now) => now.filter((x) => x.id !== image.id))}><X className="size-3.5" aria-hidden /></button>
              </li>
            ))}
            {uploading ? <li role="status" className="grid size-16 place-items-center rounded-lg border text-sm text-muted">Loading</li> : null}
          </ul>
        ) : null}
        <div className="flex items-end gap-1">
          {can?.images ? (
            <>
              <input ref={picker} type="file" accept={can.image_types.join()} multiple hidden aria-label="Choose images" onChange={(e) => { void attach([...(e.target.files ?? [])]); e.target.value = ""; }} />
              <IconButton label="Add images" disabled={!!blocked} onClick={() => picker.current?.click()}><ImagePlus /></IconButton>
            </>
          ) : null}
          <textarea aria-label="Your message" placeholder={blocked ?? (recorder.state === "recording" ? "Listening" : recorder.state === "writing" ? "Writing down what you said" : "Write a message")} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} onPaste={(e) => { if (e.clipboardData.files.length) void attach(e.clipboardData.files); }} disabled={!!blocked} rows={1} maxLength={8000} autoFocus={autoFocus} className="field-sizing-content max-h-48 min-h-10 min-w-0 flex-1 resize-none bg-transparent px-2 py-2 outline-none disabled:cursor-not-allowed" />
          {can?.transcription && recorder.possible ? (
            recorder.state === "recording"
              ? <IconButton label="Stop speaking" className="bg-bad-bg text-bad" onClick={recorder.stop}><Square /></IconButton>
              : <IconButton label="Speak" disabled={!!blocked || recorder.state === "writing"} onClick={recorder.start}><Mic /></IconButton>
          ) : null}
          {onStop ? <IconButton label="Stop the answer" onClick={onStop} className="bg-hover text-ink"><Square /></IconButton> : (
            <button type="submit" aria-label="Send" title="Send" disabled={!ready} className="inline-grid size-10 shrink-0 place-items-center rounded-lg bg-brand text-on-brand transition-colors hover:bg-brand-hover disabled:cursor-not-allowed disabled:bg-hover disabled:text-muted"><ArrowUp className="size-5" aria-hidden /></button>
          )}
        </div>
      </form>
    </div>
  );
}

/** Records the microphone and hands on what was said. The text is not sent: the user reads it first. */
function useRecorder(area: Area, onText: (words: string) => void, onProblem: (error: unknown) => void) {
  const [state, setState] = useState<"recording" | "writing" | null>(null);
  const running = useRef<MediaRecorder | null>(null);
  const left = useRef(false);
  useEffect(() => {
    left.current = false;
    return () => { left.current = true; running.current?.stop(); };
  }, []);

  const start = async () => {
    onProblem(null);
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      onProblem(new ApiError(0, "microphone", "", 0));
      return;
    }
    const recorder = new MediaRecorder(stream);
    const pieces: Blob[] = [];
    recorder.ondataavailable = (e) => pieces.push(e.data);
    recorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      running.current = null;
      if (left.current) return;
      setState("writing");
      const body = new FormData();
      body.set("file", new File(pieces, fileName(recorder.mimeType), { type: recorder.mimeType }));
      try {
        const { text } = await api<{ text: string }>(area, "audio/transcriptions", { method: "POST", body });
        if (text.trim()) onText(text.trim());
      } catch (error) { onProblem(error); } finally { setState(null); }
    };
    if (left.current) return stream.getTracks().forEach((t) => t.stop());
    running.current = recorder;
    recorder.start();
    setState("recording");
  };
  // Browsers offer the microphone only over https and on localhost.
  const possible = typeof navigator !== "undefined" && !!navigator.mediaDevices && typeof MediaRecorder !== "undefined";
  return { state, possible, start, stop: () => running.current?.stop() };
}
