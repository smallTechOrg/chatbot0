import { describe, expect, it } from "vitest";
import { fileProblem, fileSize, isImageFile } from "./media";

describe("fileProblem", () => {
  it("accepts images and documents", () => {
    for (const name of ["a.jpg", "A.JPEG", "b.png", "c.pdf", "d.txt", "e.docx", "f.xlsx", "g.pptx", "h.doc", "i.xls", "j.ppt"]) {
      expect(fileProblem({ name, size: 1000 })).toBeNull();
    }
  });
  it("refuses other types, empty files and files over the limits", () => {
    expect(fileProblem({ name: "x.zip", size: 10 })).toBe("This file type can't be sent on WhatsApp.");
    expect(fileProblem({ name: "x.exe", size: 10 })).toBe("This file type can't be sent on WhatsApp.");
    expect(fileProblem({ name: "noext", size: 10 })).toBe("This file type can't be sent on WhatsApp.");
    expect(fileProblem({ name: "a.pdf", size: 0 })).toBe("That file is empty.");
    expect(fileProblem({ name: "a.pdf", size: 16 * 1024 * 1024 + 1 })).toBe("That file is too large. The limit is 16 MB.");
    expect(fileProblem({ name: "a.pdf", size: 16 * 1024 * 1024 })).toBeNull();
    expect(fileProblem({ name: "a.jpg", size: 6 * 1024 * 1024 })).toMatch(/at most 5 MB/);
  });
  it("tells images from documents", () => {
    expect(isImageFile("a.PNG")).toBe(true);
    expect(isImageFile("a.pdf")).toBe(false);
  });
});

describe("fileSize", () => {
  it("formats sizes", () => {
    expect(fileSize(500)).toBe("500 B");
    expect(fileSize(48213)).toBe("47 KB");
    expect(fileSize(1.5 * 1024 * 1024)).toBe("1.5 MB");
    expect(fileSize(null)).toBe("");
  });
});
