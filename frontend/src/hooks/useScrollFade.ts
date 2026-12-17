"use client";
// Marks a horizontally scrolling row with data-fade="start" | "end" | "both" | "none" so CSS can fade the edge that
// has more content behind it (see [data-fade] in styles/site.css). Re-measures on scroll and when the size changes.
import { useEffect, useRef } from "react";

export function useScrollFade<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const more = el.scrollWidth - el.clientWidth > 2;
      const atStart = el.scrollLeft <= 2;
      const atEnd = el.scrollLeft + el.clientWidth >= el.scrollWidth - 2;
      el.dataset.fade = !more ? "none" : atStart ? "end" : atEnd ? "start" : "both";
    };
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    window.addEventListener("resize", measure);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(el);
    for (const child of Array.from(el.children)) observer?.observe(child);
    return () => {
      el.removeEventListener("scroll", measure);
      window.removeEventListener("resize", measure);
      observer?.disconnect();
    };
  });
  return ref;
}
