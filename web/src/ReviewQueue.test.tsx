// Tests for the review queue page: sorted by the API's risk, a blind item shows no value and cannot be accepted before a matching entry, an empty queue says so.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReviewQueue, sortByRisk } from "./ReviewQueue";
import fixture from "./fixtures/review_session.json";
import type { ReviewItem } from "./types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function fakeApi(session: unknown, blindMatch = true, finish: unknown = { result: "PASS" }) {
  const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url.endsWith("/session")) return session === 401 ? json({ detail: "user id or password is wrong" }, 401) : json(session);
    if (url.endsWith("/blind")) return json({ match: blindMatch, tries_left: "2" });
    if (url.endsWith("/accept") || url.endsWith("/reject")) return json({ decided: "ok" });
    if (url.endsWith("/finish")) return json(finish);
    return json({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function startSession() {
  render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
  signIn();
  await screen.findAllByTestId("queue-item");
}

function signIn() {
  fireEvent.change(screen.getByLabelText(/Your user id/), { target: { value: "alice" } });
  fireEvent.change(screen.getByLabelText(/Password/), { target: { value: "pw-alice-1234" } });
  fireEvent.click(screen.getByRole("button", { name: "Start review" }));
}

describe("review queue page", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists the items by the API's risk, highest first (the fixture lists them in the wrong order on purpose)", async () => {
    fakeApi(fixture);
    await startSession();
    expect(screen.getAllByTestId("queue-item").map((li) => li.getAttribute("data-item-id"))).toEqual(["i-bb22", "i-cc33", "i-aa11"]);
  });

  it("works with opaque item refs only: the items carry no fact id, and every request names an item by its ref", async () => {
    const fetchMock = fakeApi(fixture);
    await startSession();
    expect(JSON.stringify(fixture.items)).not.toContain("fact_id");
    fireEvent.click(screen.getAllByRole("button", { name: "Reject" })[0]);
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => String(c[0]).endsWith("/reject"))).toBe(true));
    const call = fetchMock.mock.calls.find((c) => String(c[0]).endsWith("/reject"))!;
    expect(JSON.parse((call[1] as RequestInit).body as string)).toEqual({ session_id: "sess-1", item_id: "i-bb22" });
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

  it("an empty queue says nothing needs a human; finishing shows only the API's PASS (no counts)", async () => {
    fakeApi({ ...fixture, items: [], count: "0" });
    render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
    signIn();
    expect(await screen.findByText(/Nothing needs a human/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Finish review" }));
    const status = await screen.findByText(/Review finished/);
    expect(status.textContent).toContain("PASS");
    expect(status.textContent).not.toMatch(/caught|rejections|\d\/\d/i);
  });

  it("shows FAIL as the API sent it (the page does not work out a result) and still no counts", async () => {
    fakeApi({ ...fixture, items: [], count: "0" }, true, { result: "FAIL" });
    render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
    signIn();
    await screen.findByText(/Nothing needs a human/);
    fireEvent.click(screen.getByRole("button", { name: "Finish review" }));
    const status = await screen.findByText(/Review finished/);
    expect(status.textContent).toContain("FAIL");
    expect(status.textContent).not.toContain("PASS");
    expect(status.textContent).not.toMatch(/caught|rejections|\d\/\d/i);
  });

  it("a sign-in without an assignment shows the API's message and no queue", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: { code: "NO_ASSIGNMENT", message: "no review is assigned to you for this run: ask an admin to assign one" } }, 409)));
    render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
    signIn();
    expect(await screen.findByRole("alert")).toHaveTextContent("ask an admin to assign one");
    expect(screen.queryAllByTestId("queue-item")).toHaveLength(0);
  });

  it("asks for a password (hidden), keeps Start off until it is typed, and sends it only to the API", async () => {
    const fetchMock = fakeApi(fixture);
    render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
    const password = screen.getByLabelText(/Password/) as HTMLInputElement;
    expect(password.type).toBe("password");
    fireEvent.change(screen.getByLabelText(/Your user id/), { target: { value: "alice" } });
    expect((screen.getByRole("button", { name: "Start review" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(password, { target: { value: "pw-alice-1234" } });
    fireEvent.click(screen.getByRole("button", { name: "Start review" }));
    await screen.findAllByTestId("queue-item");
    const call = fetchMock.mock.calls.find((c) => String(c[0]).endsWith("/session"))!;
    expect(JSON.parse((call[1] as RequestInit).body as string)).toEqual({ user_id: "alice", password: "pw-alice-1234" });
    expect(document.body.textContent).not.toContain("pw-alice-1234");
  });

  it("a refused sign-in shows the API's message and no queue", async () => {
    fakeApi(401);
    render(<ReviewQueue runId="run-test" title="2.3" onBack={() => undefined} />);
    signIn();
    expect(await screen.findByRole("alert")).toHaveTextContent("user id or password is wrong");
    expect(screen.queryAllByTestId("queue-item")).toHaveLength(0);
  });
});
