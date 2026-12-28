import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ChatCtas, { OPEN_CHAT_EVENT } from "./ChatCtas";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ChatCtas", () => {
  it("links to WhatsApp", () => {
    render(<ChatCtas />);
    const link = screen.getByRole("link", { name: "Chat on WhatsApp" });
    expect(link.getAttribute("href")).toMatch(/^https:\/\/wa\.me\/919187878068\?text=/);
  });

  it("opens the widget with the open-chat-widget event on chatbot0's own host", () => {
    vi.stubGlobal("location", { ...window.location, hostname: "chatbot0.smalltech.in" });
    const heard = vi.fn();
    window.addEventListener(OPEN_CHAT_EVENT, heard);
    render(<ChatCtas />);
    fireEvent.click(screen.getByRole("button", { name: "Chat with us" }));
    window.removeEventListener(OPEN_CHAT_EVENT, heard);
    expect(heard).toHaveBeenCalledTimes(1);
  });

  it("falls back to WhatsApp where the widget is not loaded", () => {
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    render(<ChatCtas />);
    fireEvent.click(screen.getByRole("button", { name: "Chat with us" }));
    expect(open).toHaveBeenCalledWith(expect.stringContaining("wa.me/919187878068"), "_blank", "noopener");
  });
});
