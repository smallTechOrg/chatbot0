import { afterEach, describe, expect, it, vi } from "vitest";
import { inbox, setCsrfToken } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("inbox.sendMedia", () => {
  it("posts multipart with the CSRF header and no JSON content type", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ message: { id: 1 }, conversation: { id: 2 } }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    setCsrfToken("tok123");
    const file = new File(["%PDF-1.4"], "Invoice.pdf", { type: "application/pdf" });
    await inbox.sendMedia(2, file, "  Here  ");
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/inbox/conversations/2/media");
    expect(init.method).toBe("POST");
    expect(init.headers["X-CSRF-Token"]).toBe("tok123");
    expect(init.headers["Content-Type"]).toBeUndefined();
    expect(init.body).toBeInstanceOf(FormData);
    const form = init.body as FormData;
    expect((form.get("file") as File).name).toBe("Invoice.pdf");
    expect(form.get("caption")).toBe("Here");
  });

  it("leaves the caption out when empty", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    await inbox.sendMedia(2, new File(["x"], "a.png"), "");
    expect((fetchMock.mock.calls[0][1].body as FormData).has("caption")).toBe(false);
  });
});
