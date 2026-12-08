// The embed snippet a customer pastes into their site.

import { WIDGET_FRAME_PATH, WIDGET_ORIGIN } from "@/content/site";

/** The one-line script a customer pastes into their site. */
export function buildEmbedScript(colour: string): string {
  return [
    "<script",
    `  src="${WIDGET_ORIGIN}/embed.js"`,
    `  data-chat-url="${WIDGET_ORIGIN}${WIDGET_FRAME_PATH}"`,
    `  data-colour="${colour}"`,
    '  data-tagline="Chat with us"',
    "  defer",
    "></script>",
  ].join("\n");
}
