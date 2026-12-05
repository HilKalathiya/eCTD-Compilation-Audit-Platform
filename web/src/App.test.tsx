// Tests for the dossier page: tree from a fixture, blockers on top, score text equals the fixture, and the error and collapse behaviour.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { blockersFirst } from "./DossierTree";
import fixture from "./fixtures/dossier.json";
import type { DossierNode } from "./types";

function answerWith(body: unknown, status = 200) {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status })));
}

const order = () => screen.getAllByTestId("row").map((row) => row.getAttribute("data-node-id"));
const rowOf = (id: string) => screen.getAllByTestId("row").find((row) => row.getAttribute("data-node-id") === id) as HTMLElement;

describe("dossier page", () => {
  beforeEach(() => answerWith(fixture));
  afterEach(() => vi.unstubAllGlobals());

  it("renders the tree: modules, sections and runs", async () => {
    render(<App />);
    expect(await screen.findByText("3.2.P.5 Control of drug product")).toBeInTheDocument();
    expect(screen.getByText("Module 2 Common technical document summaries")).toBeInTheDocument();
    expect(screen.getByText("2.3 Quality overall summary")).toBeInTheDocument();
    expect(screen.getByText("3.2.P.8.3 Stability data")).toBeInTheDocument();
    expect(order()).toHaveLength(8);
  });

  it("puts blockers on top at every level (the fixture lists them in the wrong order on purpose)", async () => {
    render(<App />);
    await screen.findByText("3.2.P.5 Control of drug product");
    expect(order()).toEqual(["M3", "3.2.P.5", "run-bbbb", "3.2.P.8.3", "run-cccc", "M2", "2.3", "run-aaaa"]);
  });

  it("shows the proof score text exactly as the API wrote it, with its status chip, checks and owner", async () => {
    render(<App />);
    await screen.findByText("3.2.P.5 Control of drug product");
    const row = within(rowOf("3.2.P.5"));
    expect(row.getByText("65/66 (98.5%)")).toBeInTheDocument();
    expect(row.getByText("Blocked")).toBeInTheDocument();
    expect(row.getByText("10/11")).toBeInTheDocument();
    const approved = within(rowOf("3.2.P.8.3"));
    expect(approved.getByText("Approved")).toBeInTheDocument();
    expect(approved.getByText("Alice Example")).toBeInTheDocument();
    expect(within(rowOf("2.3")).getByText("Needs review")).toBeInTheDocument();
  });

  it("lists the blocker codes and draws the bar with the API's percent text", async () => {
    render(<App />);
    await screen.findByText("3.2.P.5 Control of drug product");
    expect(screen.getAllByText("UNTRACED_NUMBERS").length).toBeGreaterThan(0);
    const fill = rowOf("3.2.P.5").querySelector(".fill") as HTMLElement;
    expect(fill.style.width).toBe("98.5%");
  });

  it("collapses and expands a node", async () => {
    render(<App />);
    await screen.findByText("3.2.P.5 Control of drug product");
    fireEvent.click(screen.getByRole("button", { name: "Collapse Module 3 Quality" }));
    expect(screen.queryByText("3.2.P.5 Control of drug product")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Expand Module 3 Quality" }));
    expect(screen.getByText("3.2.P.5 Control of drug product")).toBeInTheDocument();
  });

  it("shows the API note", async () => {
    render(<App />);
    expect(await screen.findByText("local demo, not a validated Part 11 system")).toBeInTheDocument();
  });
});

describe("when the API cannot be used", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says so when the API answers with an error", async () => {
    answerWith({ detail: "no" }, 503);
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The API answered 503");
  });

  it("says so when the API is not reachable", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    render(<App />);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Failed to fetch"));
  });

  it("says there is nothing yet for an empty ledger", async () => {
    answerWith({ dossier: [], note: "n" });
    render(<App />);
    expect(await screen.findByText("No runs in the ledger yet.")).toBeInTheDocument();
  });
});

describe("blockersFirst (can fail: a wrong order is caught)", () => {
  const make = (id: string, status: DossierNode["status"]): DossierNode => ({
    id, label: id, kind: "section", status, proof_score: "0/0", proof_percent: "n/a", checks: "0/0", owner: null, blockers: [], run_id: null, children: [],
  });

  it("orders BLOCKED, NEEDS_REVIEW, APPROVED, then by id", () => {
    const sorted = blockersFirst([make("b", "APPROVED"), make("c", "NEEDS_REVIEW"), make("a", "APPROVED"), make("z", "BLOCKED")]);
    expect(sorted.map((n) => n.id)).toEqual(["z", "c", "a", "b"]);
  });

  it("does not change the list it was given", () => {
    const input = [make("b", "APPROVED"), make("a", "BLOCKED")];
    blockersFirst(input);
    expect(input.map((n) => n.id)).toEqual(["b", "a"]);
  });
});
