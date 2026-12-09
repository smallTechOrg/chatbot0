// What the composer lets a person attach (mirrors api.md "Phase 3" and inbox/media_rules.py; the server checks again).
export const MAX_UPLOAD_BYTES = 16 * 1024 * 1024;
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
export const MAX_CAPTION = 1024;

const IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png"];
const DOCUMENT_EXTENSIONS = [".pdf", ".txt", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"];
export const ACCEPT = [...IMAGE_EXTENSIONS, ...DOCUMENT_EXTENSIONS].join(",");

function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot).toLowerCase();
}

export function isImageFile(name: string): boolean {
  return IMAGE_EXTENSIONS.includes(extensionOf(name));
}

/** The reason a file cannot be sent, or null when it can. */
export function fileProblem(file: { name: string; size: number }): string | null {
  const ext = extensionOf(file.name);
  if (!IMAGE_EXTENSIONS.includes(ext) && !DOCUMENT_EXTENSIONS.includes(ext)) return "This file type can't be sent on WhatsApp.";
  if (file.size === 0) return "That file is empty.";
  if (file.size > MAX_UPLOAD_BYTES) return "That file is too large. The limit is 16 MB.";
  if (IMAGE_EXTENSIONS.includes(ext) && file.size > MAX_IMAGE_BYTES) return "Images can be at most 5 MB. Send it as a smaller picture.";
  return null;
}

/** "48 KB", "1.2 MB". */
export function fileSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
