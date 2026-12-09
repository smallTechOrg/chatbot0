"use client";
// The file of one message: an image inline (tap for full size), a player for voice notes and videos, a chip with a
// download link for documents. Files are served by the authenticated endpoint, never from a public link.
import { useState } from "react";
import type { InboxMedia } from "@/lib/api";
import { fileSize } from "./media";

const KIND_LABEL: Record<string, string> = {
  image: "Photo",
  audio: "Voice message",
  video: "Video",
  document: "Document",
  sticker: "Sticker",
};

export default function MediaView({ kind, media, stale = false }: { kind: string; media: InboxMedia; stale?: boolean }) {
  const [broken, setBroken] = useState(false);
  const name = media.filename || KIND_LABEL[kind] || "File";
  const label = KIND_LABEL[kind] ?? "File";

  // A download that never finished (the server stopped mid-way) stays pending: after a while offer a retry.
  if (media.status === "pending" && !stale) {
    return (
      <p className="rounded-md bg-line/60 px-2 py-1 text-xs" role="status">
        {media.url ? `Loading ${label.toLowerCase()}…` : `Uploading ${name}…`}
      </p>
    );
  }
  if (media.status === "too_large") {
    return <p className="rounded-md bg-line/60 px-2 py-1 text-xs font-semibold">File too large to keep</p>;
  }
  if (media.status === "failed" || media.status === "pending" || broken) {
    return (
      <p className="rounded-md bg-line/60 px-2 py-1 text-xs">
        <span className="font-semibold">Couldn&apos;t save this file</span>{" "}
        <a href={media.url} target="_blank" rel="noopener noreferrer" className="underline">
          Try again
        </a>
      </p>
    );
  }
  if (kind === "image" || kind === "sticker") {
    return (
      <a href={media.url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${name} full size`}>
        {/* eslint-disable-next-line @next/next/no-img-element -- an authenticated file, not a static asset */}
        <img
          src={media.url}
          alt={name}
          loading="lazy"
          onError={() => setBroken(true)}
          className="max-h-72 max-w-full rounded-lg object-contain"
        />
      </a>
    );
  }
  if (kind === "audio") {
    return <audio controls preload="none" src={media.url} aria-label={`${label}`} onError={() => setBroken(true)} className="max-w-full" />;
  }
  if (kind === "video") {
    return (
      <video controls preload="metadata" src={media.url} aria-label={`${label}`} onError={() => setBroken(true)} className="max-h-72 max-w-full rounded-lg" />
    );
  }
  return (
    <a
      href={media.url}
      download={name}
      className="flex items-center gap-2 rounded-md bg-line/60 px-2 py-2 text-xs font-semibold hover:bg-line"
    >
      <span aria-hidden="true">📄</span>
      <span className="min-w-0 flex-1 truncate">{name}</span>
      {media.size !== null && <span className="font-normal text-muted">{fileSize(media.size)}</span>}
      <span className="underline">Download</span>
    </a>
  );
}
