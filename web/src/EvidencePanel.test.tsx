// Tests for the evidence panel: a CSV row with the highlighted cell, the PDF view (mocked), "no source" for an untraced chip, SOURCE_CHANGED, and the one-click fix sending fact ids only.
import type { Editor } from "@tiptap/core";
import { NodeSelection } from "@tiptap/pm/state";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EvidencePanel } from "./EvidencePanel";
import docFixture from "./fixtures/section_doc.json";
import { SectionWorkspace } from "./SectionWorkspace";
import type { DraftBlock, DraftChip, DraftVerdict, Evidence, PanelChip } from "./types";

vi.mock("./PdfView", () => ({
  default: (props: { fileId: string; page: number; box: unknown }) => <div data-testid="pdf-mock" data-file={props.fileId} data-page={props.page} data-box={props.box ? "yes" : "no"} />,
}));

const CSV: Evidence = {
  kind: "csv_row", fact_id: "F-VERIFIED", file: "finerenone_stability.csv", row: "5",
  header: ["condition", "month", "attribute", "value", "unit"], cells: ["20-25C CRT", "36", "expiry_period_proposed", "36", "months"],
  highlight: "value", highlight_index: "3", cell_text: "36", cell_equals_fact: "true", derived_from: null,
};
const PDF: Evidence = { kind: "pdf", fact_id: "F-PDF", file: "Q3B_R2", file_id: "Q3B_R2", page: "7", box: null };
const chip = (state: PanelChip["state"], factId: string | null = "F-VERIFIED"): PanelChip => ({ factId, label: "shelf", value: "36", unit: "months", state, reason: "r" });

function answer(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

afterEach(() => vi.unstubAllGlobals());

describe("evidence panel", () => {
  it("renders the CSV row with the value cell highlighted", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(CSV)));
    render(<EvidencePanel runId="run-a" chip={chip("VERIFIED")} onClose={() => undefined} />);
    await waitFor(() => expect(screen.getByTestId("csv-source")).toBeInTheDocument());
    expect(screen.getByText(/finerenone_stability.csv, row 5/)).toBeInTheDocument();
    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual(CSV.kind === "csv_row" ? CSV.header : []);
    const hit = document.querySelectorAll('td[data-highlight="true"]');
    expect(hit).toHaveLength(1);
    expect(hit[0].textContent).toBe("36");
    expect(hit[0].className).toContain("source-hit");
    expect(document.querySelectorAll("td")).toHaveLength(5);
  });

  it("asks for the source by fact id and run id only", async () => {
    const fetcher = vi.fn(async () => answer(CSV));
    vi.stubGlobal("fetch", fetcher);
    render(<EvidencePanel runId="run-a" chip={chip("VERIFIED", "M23-P8|20-25C CRT|x|36")} onClose={() => undefined} />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    const url = String((fetcher.mock.calls[0] as unknown as [string])[0]);
    expect(url).toContain("/evidence/M23-P8%7C20-25C%20CRT%7Cx%7C36?run_id=run-a");
    expect(url).not.toMatch(/path|file=/);
  });

  it("shows a PDF page (viewer mocked) and says so when no box is stored", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(PDF)));
    render(<EvidencePanel runId="run-a" chip={chip("VERIFIED", "F-PDF")} onClose={() => undefined} />);
    const view = await screen.findByTestId("pdf-mock");
    expect(view.getAttribute("data-page")).toBe("7");
    expect(view.getAttribute("data-box")).toBe("no");
    expect(screen.getByText(/page only, no box stored/)).toBeInTheDocument();
  });

  it("passes a stored box to the viewer and drops the 'no box' note", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ ...PDF, box: { x0: "1", y0: "2", x1: "3", y1: "4" } })));
    render(<EvidencePanel runId="run-a" chip={chip("VERIFIED", "F-PDF")} onClose={() => undefined} />);
    const view = await screen.findByTestId("pdf-mock");
    expect(view.getAttribute("data-box")).toBe("yes");
    expect(screen.queryByText(/no box stored/)).toBeNull();
  });

  it("an untraced chip says 'no source' and asks the API for nothing", () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    render(<EvidencePanel runId="run-a" chip={chip("UNTRACED", null)} onClose={() => undefined} />);
    expect(screen.getByTestId("no-source").textContent).toMatch(/No source/);
    expect(fetcher).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Use source value" })).toBeNull();
  });

  it("shows SOURCE_CHANGED as a clear refusal", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ detail: { code: "SOURCE_CHANGED", message: "the source file has changed" } }, 409)));
    render(<EvidencePanel runId="run-a" chip={chip("VERIFIED")} onClose={() => undefined} />);
    const alert = await screen.findByRole("alert");
    expect(alert.getAttribute("data-code")).toBe("SOURCE_CHANGED");
    expect(alert.textContent).toContain("Source changed");
    expect(screen.queryByTestId("csv-source")).toBeNull();
  });

  it("'Use source value' is offered on a MISMATCH chip only", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(CSV)));
    const used = vi.fn();
    const { rerender } = render(<EvidencePanel runId="run-a" chip={chip("MISMATCH")} onClose={() => undefined} onUseSource={used} />);
    fireEvent.click(await screen.findByRole("button", { name: "Use source value" }));
    expect(used).toHaveBeenCalledWith("F-VERIFIED");
    for (const state of ["VERIFIED", "STALE", "HUMAN_REVIEW", "UNTRACED"] as const) {
      rerender(<EvidencePanel runId="run-a" chip={chip(state)} onClose={() => undefined} onUseSource={used} />);
      expect(screen.queryByRole("button", { name: "Use source value" })).toBeNull();
    }
  });
});

const posts: { dryRun: boolean; blocks: DraftBlock[] }[] = [];
const FIXED: DraftChip[] = [
  { fact_id: "F-VERIFIED", value: "36", unit: "months", state: "VERIFIED", reason: "" },
  { fact_id: "F-MISMATCH", value: "20", unit: "C", state: "VERIFIED", reason: "the value is read from the fact store of the run" },
  { fact_id: "F-STALE", value: "15", unit: "C", state: "STALE", reason: "" },
  { fact_id: "F-REVIEW", value: "30", unit: "C", state: "HUMAN_REVIEW", reason: "" },
];

function serveWorkspace(chips: DraftChip[] = FIXED) {
  posts.length = 0;
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as { blocks: DraftBlock[]; dry_run: boolean };
      posts.push({ dryRun: body.dry_run, blocks: body.blocks });
      const verdict: DraftVerdict = { run_id: "run-aaaa", dry_run: body.dry_run, verdict: "PASS", problems: [], untraced: [], chip_removed: false, removed: [], saved_folder: body.dry_run ? null : "drafts/run-aaaa/edit_1", chips, note: "n" };
      return answer(verdict);
    }
    if (String(url).includes("/evidence/")) return answer(CSV);
    return answer(docFixture);
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

async function openWorkspace(): Promise<Editor> {
  let editor: Editor | undefined;
  render(<SectionWorkspace runId="run-aaaa" title="2.3" onBack={() => undefined} debounceMs={0} onEditor={(e) => (editor = e)} />);
  await waitFor(() => expect(document.querySelectorAll("[data-fact-chip]").length).toBeGreaterThan(0));
  await waitFor(() => expect(editor).toBeDefined());
  return editor as Editor;
}

function select(editor: Editor, state: string) {
  let at = -1;
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "factChip" && node.attrs.state === state) at = pos;
  });
  act(() => {
    editor.view.dispatch(editor.state.tr.setSelection(NodeSelection.create(editor.state.doc, at)));
  });
}

describe("evidence panel inside the workspace", () => {
  it("every chip state can be opened; the untraced one says 'no source'", async () => {
    const fetcher = serveWorkspace();
    const editor = await openWorkspace();
    for (const state of ["VERIFIED", "MISMATCH", "STALE", "HUMAN_REVIEW"]) {
      select(editor, state);
      await waitFor(() => expect(screen.getByTestId("csv-source")).toBeInTheDocument());
      expect(screen.getByTestId("panel-chip")).toBeInTheDocument();
    }
    const before = fetcher.mock.calls.length;
    select(editor, "UNTRACED");
    await waitFor(() => expect(screen.getByTestId("no-source")).toBeInTheDocument());
    expect(fetcher.mock.calls.length).toBe(before);
  });

  it("'Use source value' saves a NEW draft with fact ids only and the chip becomes verified with the API's value", async () => {
    serveWorkspace();
    const editor = await openWorkspace();
    select(editor, "MISMATCH");
    fireEvent.click(await screen.findByRole("button", { name: "Use source value" }));
    await waitFor(() => expect(posts.some((p) => !p.dryRun)).toBe(true));
    const saved = posts.filter((p) => !p.dryRun)[0];
    for (const b of saved.blocks) {
      for (const p of b.parts) expect(Object.keys(p).sort()).toEqual(p.t === "chip" ? ["fact_id", "t"] : ["t", "text"]); // no value, state or unit ever leaves the page
    }
    expect(JSON.stringify(saved.blocks)).not.toContain('"21"');
    await waitFor(() => expect(document.querySelector('[data-fact-chip][data-fact-id="F-MISMATCH"]')?.textContent).toBe("20"));
    expect(document.querySelector('[data-fact-chip][data-fact-id="F-MISMATCH"]')?.getAttribute("data-state")).toBe("VERIFIED");
    expect(screen.getByTestId("saved").textContent).toContain("drafts/run-aaaa/edit_1");
    expect(screen.queryByRole("button", { name: "Use source value" })).toBeNull(); // it is VERIFIED now
  });

  it("T-094: after a fix click the checklist counts the draft answer, so DRAFT_UNCHECKED is 1 (it was 0 in the run's own document)", async () => {
    serveWorkspace([
      { fact_id: "F-VERIFIED", value: "36", unit: "months", state: "VERIFIED", reason: "" },
      { fact_id: "F-MISMATCH", value: "20", unit: "C", state: "DRAFT_UNCHECKED", reason: "the cross-check did not trace this fact" },
      { fact_id: "F-STALE", value: "15", unit: "C", state: "VERIFIED", reason: "" },
    ]);
    const editor = await openWorkspace();
    const count = (s: string) => document.querySelector(`[data-state-count="${s}"] strong`)?.textContent;
    expect([count("DRAFT_UNCHECKED"), count("MISMATCH")]).toEqual(["0", "1"]); // the run's own document
    select(editor, "MISMATCH");
    fireEvent.click(await screen.findByRole("button", { name: "Use source value" }));
    await waitFor(() => expect(count("DRAFT_UNCHECKED")).toBe("1"));
    expect([count("VERIFIED"), count("MISMATCH"), count("STALE")]).toEqual(["2", "0", "0"]); // counted from the answer's three chips
  });
});
