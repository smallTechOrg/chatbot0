import { describe, expect, it } from "vitest";
import { buildEmbedScript } from "./embed";

describe("buildEmbedScript", () => {
  const script = buildEmbedScript("#FB8500");

  it("loads embed.js and the /embed/ frame from chatbot0, not zer0", () => {
    expect(script).toContain('src="https://chatbot0.smalltech.in/embed.js"');
    expect(script).toContain('data-chat-url="https://chatbot0.smalltech.in/embed/"');
    expect(script).not.toContain("zer0.smalltech.in");
  });

  it("carries the chosen colour and the default tagline", () => {
    expect(script).toContain('data-colour="#FB8500"');
    expect(script).toContain('data-tagline="Chat with us"');
    expect(script.endsWith("></script>")).toBe(true);
  });
});
