"use client";
// The paper clip: opens the file picker (images and documents) and hands the chosen file to the composer.
import { useRef } from "react";
import { ACCEPT } from "./media";

export default function AttachButton({ disabled, onPick }: { disabled?: boolean; onPick: (file: File) => void }) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={input}
        type="file"
        accept={ACCEPT}
        hidden
        data-testid="attach-input"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = ""; // the same file can be chosen again
          if (file) onPick(file);
        }}
      />
      <button
        type="button"
        disabled={disabled}
        title="Attach an image or file"
        aria-label="Attach an image or file"
        onClick={() => input.current?.click()}
        className="grid h-10 w-10 shrink-0 place-items-center rounded-md border border-line text-muted hover:text-ink disabled:cursor-not-allowed disabled:opacity-60"
      >
        <span aria-hidden="true">📎</span>
      </button>
    </>
  );
}
