import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({ processing: false }));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams("") }));
vi.mock("@/lib/analytics", () => ({ track: vi.fn() }));
vi.mock("@/hooks/useChat", async () => {
  const React = await import("react");
  return {
    useChat: () => {
      const [input, setInput] = React.useState("");
      return {
        chatBoxText: createRef(),
        inputRef: React.useRef<HTMLInputElement>(null),
        messages: [],
        input,
        isClient: true,
        isBotProcessing: state.processing,
        sendMessage: vi.fn(),
        sendMessageDirect: vi.fn(),
        setInput,
      };
    },
  };
});
import Widget from "./Widget";

afterEach(() => {
  cleanup();
  state.processing = false;
});

describe("Widget emoji", () => {
  it("inserts an emoji into the message input", async () => {
    render(<Widget />);
    const input = screen.getByLabelText("Message input") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "hi " } });
    input.setSelectionRange(3, 3);
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.click(screen.getByRole("button", { name: "waving hand" }));
    expect(input.value).toBe("hi 👋");
    await waitFor(() => expect(document.activeElement).toBe(input));
  });

  it("disables the emoji button while the bot is answering", () => {
    state.processing = true;
    render(<Widget />);
    expect((screen.getByRole("button", { name: "Add emoji" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
