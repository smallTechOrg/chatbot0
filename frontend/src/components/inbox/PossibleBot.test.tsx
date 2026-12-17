import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ConversationItem from "./ConversationItem";
import EventLine from "./EventLine";
import ModeBar from "./ModeBar";
import { conv, msg } from "./testkit";

afterEach(cleanup);

const flagged = conv({
  mode: "human",
  suspected_bot_at: "2026-12-17T10:00:00Z",
  needs_reply: true,
});

describe("possible bot", () => {
  it("shows a badge in the list and no badge on a normal chat", () => {
    const { rerender } = render(
      <ul>
        <ConversationItem
          conversation={flagged}
          selected={false}
          showTenant={false}
          now={Date.now()}
          onSelect={() => {}}
        />
      </ul>,
    );
    expect(screen.getByText("Possible bot")).toBeTruthy();
    expect(screen.getByText("Needs attention")).toBeTruthy();
    rerender(
      <ul>
        <ConversationItem
          conversation={conv()}
          selected={false}
          showTenant={false}
          now={Date.now()}
          onSelect={() => {}}
        />
      </ul>,
    );
    expect(screen.queryByText("Possible bot")).toBeNull();
  });

  it("shows the badge and why the bot stopped in the thread", () => {
    render(
      <ModeBar
        conversation={flagged}
        busy={false}
        onTakeover={vi.fn()}
        onHandback={vi.fn()}
      />,
    );
    expect(screen.getByText("Possible bot")).toBeTruthy();
    expect(
      screen.getByText(
        /The bot stopped replying - this looks like an automated chat/,
      ),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Hand back to bot" }),
    ).toBeTruthy();
  });

  it("draws the pause as an event line", () => {
    render(
      <EventLine
        message={msg({
          direction: "event",
          sender: "system",
          event: "bot_loop",
          body: "Bot paused: this looks like an automated chat",
        })}
      />,
    );
    expect(
      screen.getByText(/Bot paused: this looks like an automated chat/),
    ).toBeTruthy();
  });
});
