// Tests for the review queue page: sorted by the API's risk, a blind item shows no value and cannot be accepted before a matching entry, an empty queue says so.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReviewQueue, sortByRisk } from "./ReviewQueue";
import fixture from "./fixtures/review_session.json";
import type { ReviewItem } from "./types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function fakeApi(session: unknown, blindMatch = true) {
  const fetchMock = vi.fn(async (url: string) => {
    if (url.endsWith("/session")) return json(session);
    if (url.endsWith("/blind")) return json({ match: blindMatch, tries_left: "2" });
    if (url.endsWith("/accept") || url.endsWith("/reject")) return json({ decided: "ok" });
    if (url.endsWith("/finish")) return json({ caught: "3", total: "3", challenges: "3/3", accepted: "0", rejected: "3" });
    return json({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function startSession() {
  render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
  fireEvent.change(screen.getByLabelText(/Your user id/), { target: { value: "alice" } });
  fireEvent.click(screen.getByRole("button", { name: "Start review" }));
  await screen.findAllByTestId("queue-item");
}

describe("review queue page", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists the items by the API's risk, highest first (the fixture lists them in the wrong order on purpose)", async () => {
    fakeApi(fixture);
    await startSession();
    expect(screen.getAllByTestId("queue-item").map((li) => li.getAttribute("data-item-id"))).toEqual(["F-blind", "F-mid", "F-low"]);
  });

  it("sorts by the number inside the text, so 165 is above 60 and ties keep a stable order", () => {
    const make = (id: string, risk: string) => ({ item_id: id, risk }) as ReviewItem;
    expect(sortByRisk([make("b", "60"), make("a", "60"), make("c", "165")]).map((i) => i.item_id)).toEqual(["c", "a", "b"]);
  });

  it("a blind item shows where to look but no value, and cannot be accepted before a matching entry", async () => {
    fakeApi(fixture);
    await startSession();
    const blind = screen.getAllByTestId("queue-item")[0];
    expect(blind.textContent).toContain("stab.csv row=9");
    expect(blind.textContent).not.toContain("Shown value");
    expect((screen.getByLabelText(/Typed value for Impurity/) as HTMLInputElement).value).toBe("");
    const accept = blind.querySelectorAll("button")[1] as HTMLButtonElement;
    expect(accept.textContent).toBe("Accept");
    expect(accept.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Typed value for Impurity/), { target: { value: "0.41" } });
    fireEvent.click(screen.getByRole("button", { name: "Check entry" }));
    await waitFor(() => expect(accept.disabled).toBe(false));
  });

  it("a wrong blind entry keeps Accept switched off and says so", async () => {
    fakeApi(fixture, false);
    await startSession();
    fireEvent.change(screen.getByLabelText(/Typed value for Impurity/), { target: { value: "9.99" } });
    fireEvent.click(screen.getByRole("button", { name: "Check entry" }));
    expect(await screen.findByText(/Does not match/)).toBeInTheDocument();
    expect((screen.getAllByTestId("queue-item")[0].querySelectorAll("button")[1] as HTMLButtonElement).disabled).toBe(true);
  });

  it("an empty queue says nothing needs a human; finishing shows only the challenge count", async () => {
    fakeApi({ ...fixture, items: [], count: "0" });
    render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
    fireEvent.change(screen.getByLabelText(/Your user id/), { target: { value: "alice" } });
    fireEvent.click(screen.getByRole("button", { name: "Start review" }));
    expect(await screen.findByText(/Nothing needs a human/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Finish review" }));
    expect(await screen.findByText("Challenges caught 3/3")).toBeInTheDocument();
  });
});
