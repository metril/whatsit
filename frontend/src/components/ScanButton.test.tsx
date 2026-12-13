import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { api } from "../api/client.ts";
import { server } from "../test/server.ts";
import { fakeDrafts } from "../test/drafts.ts";
import { SID } from "../test/sessions.ts";
import { CID } from "../test/uploads.ts";
import { ItemPicker } from "./ItemPicker.tsx";
import { ScanButton } from "./ScanButton.tsx";

const still = () => Promise.resolve(new Blob([new Uint8Array([1, 2, 3])], { type: "image/jpeg" }));
const answer = (body: object, status = 200) => {
  const seen: { type: string | null; size: number }[] = [];
  server.use(
    http.post("/api/v1/collections/:cid/scan", async ({ request }) => {
      seen.push({ type: request.headers.get("content-type"), size: (await request.arrayBuffer()).byteLength });
      return HttpResponse.json(body, { status });
    }),
  );
  return seen;
};
const place = { id: "p1", name: "Garage", children: [] };
const item = { id: "i1", name: "Claw hammer", place: "Garage", url: null };

describe("scan", () => {
  it("scan sets the place", async () => {
    const user = userEvent.setup();
    const seen = answer({ codes: ["x"], place, item: null });
    const onFound = vi.fn();
    render(<ScanButton collectionId={CID} label="Scan bin" takeStill={still} onFound={onFound} />);
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    await vi.waitFor(() => expect(onFound).toHaveBeenCalledWith(expect.objectContaining({ place })));
    expect(seen).toEqual([{ type: "image/jpeg", size: 3 }]);
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("scan of an item label sets the target", async () => {
    const user = userEvent.setup();
    const s = fakeDrafts();
    s.items = [];
    answer({ codes: ["x"], place: null, item });
    const onPick = vi.fn().mockResolvedValue(undefined);
    render(<ItemPicker search={(q, signal) => api.findItems(SID, q, signal)} collectionId={CID} quantity={2} takeStill={still} onPick={onPick} onClose={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Scan its label" }));
    await vi.waitFor(() => expect(onPick).toHaveBeenCalledWith(item, false));
  });

  it("unknown code says so", async () => {
    const user = userEvent.setup();
    answer({ codes: ["123"], place: null, item: null });
    const onFound = vi.fn();
    render(<ScanButton collectionId={CID} label="Scan bin" takeStill={still} onFound={onFound} />);
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    expect(await screen.findByRole("status")).toHaveTextContent("That code isn't a Homebox label.");
    expect(onFound).not.toHaveBeenCalled();
  });

  it("says when the camera is not ready or the server refuses", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<ScanButton collectionId={CID} label="Scan bin" takeStill={() => Promise.reject(new Error("x"))} onFound={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The camera isn't ready.");
    answer({ error: { code: "picture_too_large", message: "That picture is over 10 MB." } }, 413);
    rerender(<ScanButton collectionId={CID} label="Scan bin" takeStill={still} onFound={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    expect(await screen.findByText("That picture is over 10 MB.")).toBeInTheDocument();
  });

  it("a second tap while a scan is in flight does nothing", async () => {
    const user = userEvent.setup();
    const takeStill = vi.fn(() => new Promise<Blob>(() => {})); // the camera is still taking it
    render(<ScanButton collectionId={CID} label="Scan bin" takeStill={takeStill} onFound={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    await user.click(screen.getByRole("button", { name: "Scan bin" }));
    expect(takeStill).toHaveBeenCalledTimes(1);
  });
});
