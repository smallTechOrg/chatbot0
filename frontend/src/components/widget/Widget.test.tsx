import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  processing: false,
  host: "",
  messages: [] as { sender: string; text: string; name?: string }[],
  handler: { human: false, agent: null as string | null },
  openArgs: [] as boolean[],
}));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(state.host ? `host=${state.host}` : "") }));
vi.mock("@/lib/analytics", () => ({ track: vi.fn() }));
vi.mock("@/hooks/useChat", async () => {
  const React = await import("react");
  return {
    useChat: (_host: string, open: boolean) => {
      state.openArgs.push(open);
      const [input, setInput] = React.useState("");
      return {
        chatBoxText: createRef(),
        inputRef: React.useRef<HTMLInputElement>(null),
        messages: state.messages,
        handler: state.handler,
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
  state.host = "";
  state.messages = [];
  state.handler = { human: false, agent: null };
  state.openArgs = [];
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

describe("Widget team replies", () => {
  it("shows a team member's message with their first name, apart from the bot's", () => {
    state.messages = [
      { sender: "Bot", text: "Hi, how can I help?" },
      { sender: "Team", text: "Hello, this is Asha.", name: "Asha" },
    ];
    render(<Widget />);
    const labels = screen.getAllByTestId("team-label");
    expect(labels).toHaveLength(1);
    expect(labels[0].textContent).toBe("Asha · Team");
    expect(screen.getByText("Hello, this is Asha.")).toBeTruthy();
    expect(screen.getByText("Hi, how can I help?").closest("div")?.querySelector("[data-testid=team-label]")).toBeNull();
  });

  it("falls back to a plain label when the team member has no name", () => {
    state.messages = [{ sender: "Team", text: "Hello" }];
    render(<Widget />);
    expect(screen.getByTestId("team-label").textContent).toBe("Team member");
  });

  it("shows who has the chat only while a person has it", () => {
    const { unmount } = render(<Widget />);
    expect(screen.queryByRole("status")).toBeNull();
    unmount();
    state.handler = { human: true, agent: "Asha" };
    render(<Widget />);
    expect(screen.getByRole("status").textContent).toBe("You're chatting with Asha from the team");
    cleanup();
    state.handler = { human: true, agent: null };
    render(<Widget />);
    expect(screen.getByRole("status").textContent).toBe("A team member has joined the chat");
  });
});

describe("Widget visibility inside the embed", () => {
  const tell = (open: boolean) =>
    act(() => {
      window.dispatchEvent(new MessageEvent("message", { data: { type: "CHAT_VISIBILITY", open } }));
    });

  it("is open on its own page", () => {
    render(<Widget />);
    expect(state.openArgs.at(-1)).toBe(true);
  });

  it("is open when a host is given but there is no page around it", () => {
    state.host = "https://example.com";
    render(<Widget />);
    expect(state.openArgs.at(-1)).toBe(true);
  });

  it("starts closed in the embed, follows the page's open and close messages and announces it has loaded", () => {
    const post = vi.fn();
    const realParent = window.parent;
    Object.defineProperty(window, "parent", { configurable: true, value: { postMessage: post } });
    state.host = "https://example.com";
    render(<Widget />);
    expect(state.openArgs.at(-1)).toBe(false);
    tell(true);
    expect(state.openArgs.at(-1)).toBe(true);
    tell(false);
    expect(state.openArgs.at(-1)).toBe(false);
    expect(post).toHaveBeenCalledWith({ type: "WIDGET_READY" }, "*");
    Object.defineProperty(window, "parent", { configurable: true, value: realParent });
  });

  it("stops polling at once when the visitor closes the chat from inside", () => {
    state.host = "https://example.com";
    render(<Widget />);
    tell(true);
    fireEvent.click(screen.getByRole("button", { name: "Close chat" }));
    expect(state.openArgs.at(-1)).toBe(false);
  });
});
