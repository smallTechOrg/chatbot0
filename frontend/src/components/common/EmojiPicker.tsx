"use client";
// A small emoji button + popover for a text field. No dependency, no images: a curated set of Unicode emoji.
// Picking one inserts it at the caret (replacing any selection), closes the popover and returns focus to the field.
import styles from "./EmojiPicker.module.css";
import { useEffect, useId, useRef, useState, type RefObject } from "react";

type Entry = [char: string, name: string];

export const EMOJI_GROUPS: { label: string; emojis: Entry[] }[] = [
  {
    label: "Smileys",
    emojis: [
      ["😀", "grinning face"], ["😃", "smiling face with big eyes"], ["😄", "smiling face with open mouth"],
      ["😁", "beaming face"], ["😊", "smiling face with smiling eyes"], ["🙂", "slightly smiling face"],
      ["😉", "winking face"], ["😍", "heart eyes"], ["😘", "face blowing a kiss"], ["😂", "face with tears of joy"],
      ["🤣", "rolling on the floor laughing"], ["😅", "grinning face with sweat"], ["🤔", "thinking face"],
      ["😎", "smiling face with sunglasses"], ["😢", "crying face"], ["😮", "face with open mouth"],
    ],
  },
  {
    label: "Gestures",
    emojis: [
      ["👍", "thumbs up"], ["👎", "thumbs down"], ["👌", "OK hand"], ["👏", "clapping hands"], ["🙌", "raising hands"],
      ["🙏", "folded hands"], ["🤝", "handshake"], ["👋", "waving hand"], ["✌️", "victory hand"], ["💪", "flexed biceps"],
    ],
  },
  {
    label: "Hearts and celebration",
    emojis: [
      ["❤️", "red heart"], ["💙", "blue heart"], ["💚", "green heart"], ["✨", "sparkles"], ["🎉", "party popper"],
      ["🎊", "confetti ball"], ["🔥", "fire"], ["🌟", "glowing star"], ["💯", "hundred points"], ["🚀", "rocket"],
    ],
  },
  {
    label: "Objects",
    emojis: [
      ["✅", "check mark"], ["📞", "telephone"], ["📧", "email"], ["📅", "calendar"], ["💬", "speech bubble"],
      ["📎", "paperclip"], ["📍", "location pin"], ["⏰", "alarm clock"], ["💡", "light bulb"], ["⚠️", "warning"],
    ],
  },
];

type Field = HTMLInputElement | HTMLTextAreaElement;

export default function EmojiPicker({
  fieldRef,
  value,
  onChange,
  disabled,
  maxLength,
  align = "left",
  className = "",
  buttonClassName = "",
  popoverClassName = "",
  emojiClassName = "",
  groupLabelClassName = "",
}: {
  /** The text field the emoji goes into. */
  fieldRef: RefObject<Field | null>;
  /** The field's current (controlled) value. */
  value: string;
  onChange: (next: string) => void;
  disabled?: boolean;
  maxLength?: number;
  /** Which edge of the button the popover lines up with. */
  align?: "left" | "right";
  /** Wrapper (positioning context for the popover). */
  className?: string;
  buttonClassName?: string;
  popoverClassName?: string;
  emojiClassName?: string;
  groupLabelClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const id = useId();

  const closeToButton = () => {
    setOpen(false);
    button.current?.focus();
  };

  // A disabled field cannot keep a picker open.
  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open) return;
    popover.current?.querySelector<HTMLButtonElement>("button")?.focus();
    const onPointerDown = (event: Event) => {
      if (root.current && !root.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [open]);

  const pick = (emoji: string) => {
    const field = fieldRef.current;
    const start = field?.selectionStart ?? value.length;
    const end = field?.selectionEnd ?? value.length;
    const next = value.slice(0, start) + emoji + value.slice(end);
    setOpen(false);
    if (maxLength !== undefined && next.length > maxLength) {
      field?.focus();
      return;
    }
    onChange(next);
    const caret = start + emoji.length;
    // Wait for React to write the new value, then put the caret after the emoji.
    setTimeout(() => {
      const el = fieldRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(caret, caret);
    }, 0);
  };

  return (
    <div
      ref={root}
      className={`${className} ${styles.wrap}`}
      onKeyDown={(event) => {
        if (open && event.key === "Escape") {
          event.stopPropagation();
          closeToButton();
        }
      }}
    >
      <button
        ref={button}
        type="button"
        disabled={disabled}
        aria-label="Add emoji"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        title="Add emoji"
        className={buttonClassName}
        onClick={() => setOpen((v) => !v)}
      >
        <span aria-hidden="true">🙂</span>
      </button>
      {open && (
        <div
          ref={popover}
          id={id}
          role="dialog"
          aria-label="Emoji"
          className={`${popoverClassName} ${styles.popover} ${align === "right" ? styles.alignRight : styles.alignLeft}`}
        >
          {EMOJI_GROUPS.map((group) => (
            <div key={group.label} role="group" aria-label={group.label}>
              <p className={`${groupLabelClassName} ${styles.groupLabel}`}>
                {group.label}
              </p>
              <div className={styles.row}>
                {group.emojis.map(([char, name]) => (
                  <button
                    key={char}
                    type="button"
                    aria-label={name}
                    title={name}
                    className={`${emojiClassName} ${styles.emoji}`}
                    onClick={() => pick(char)}
                  >
                    {char}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
