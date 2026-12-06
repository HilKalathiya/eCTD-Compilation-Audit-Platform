// Tests for the section workspace: five chip colours, a chip cannot be typed over, a planted mismatch chip is red, typed digits get the untraced mark (the API decides), and the dossier opens the workspace.
import type { Editor } from "@tiptap/core";
import { NodeSelection } from "@tiptap/pm/state";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { STATE_COLOR } from "./FactChip";
import dossier from "./fixtures/dossier.json";
import docFixture from "./fixtures/section_doc.json";
import { SectionWorkspace } from "./SectionWorkspace";
import type { DraftBlock, DraftVerdict, SectionDoc } from "./types";

const STATES = ["VERIFIED", "MISMATCH", "UNTRACED", "STALE", "HUMAN_REVIEW", "DRAFT_UNCHECKED"] as const;

/** The run document of the fixture plus ONE amber chip (the fixture file itself stays as it is, so the other tests keep their five chips). */
function withAmber(): SectionDoc {
  const doc = JSON.parse(JSON.stringify(docFixture)) as SectionDoc;
  doc.blocks[2].content.push({ type: "text", text: " draft " }, { type: "chip", fact_id: "F-DRAFT", label: "dr", value: "40", unit: "C", state: "DRAFT_UNCHECKED", reason: "the cross-check did not trace this fact" });
  return doc;
}

/** What the API would answer for a draft: the real rule lives in Python; this stub only plays its answer back. */
function verdictFor(blocks: DraftBlock[], dryRun: boolean, extra: Partial<DraftVerdict> = {}): DraftVerdict {
  const untraced: DraftVerdict["untraced"] = [];
  blocks.forEach((b) => {
    const plain = b.parts.map((p) => (p.t === "chip" ? "⁣" : (p.text ?? ""))).join("");
    const at = plain.indexOf("12.5");
    if (at >= 0) untraced.push({ block: b.id, start: String(at), end: String(at + 4), text: "12.5" });
  });
  return { run_id: "run-aaaa", dry_run: dryRun, verdict: untraced.length ? "FAIL" : "PASS", problems: [], untraced, chip_removed: false, removed: [], saved_folder: null, note: "n", ...extra };
}

const posts: { dryRun: boolean; blocks: DraftBlock[] }[] = [];

function serve(doc: SectionDoc = docFixture as unknown as SectionDoc, answer: (blocks: DraftBlock[], dryRun: boolean) => DraftVerdict = verdictFor) {
  posts.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { blocks: DraftBlock[]; dry_run: boolean };
        posts.push({ dryRun: body.dry_run, blocks: body.blocks });
        return new Response(JSON.stringify(answer(body.blocks, body.dry_run)), { status: 200 });
      }
      if (String(url).endsWith("/doc")) return new Response(JSON.stringify(doc), { status: 200 });
      return new Response(JSON.stringify(dossier), { status: 200 });
    }),
  );
}

async function open(): Promise<Editor> {
  let editor: Editor | undefined;
  render(<SectionWorkspace runId="run-aaaa" title="2.3 Quality overall summary" onBack={() => undefined} debounceMs={0} onEditor={(e) => (editor = e)} />);
  await waitFor(() => expect(document.querySelectorAll("[data-fact-chip]").length).toBeGreaterThan(0));
  await waitFor(() => expect(editor).toBeDefined());
  return editor as Editor;
}

const chipEl = (state: string) => document.querySelector(`[data-fact-chip][data-state="${state}"]`) as HTMLElement;
const colorOf = (css: string) => {
  const probe = document.createElement("span");
  probe.style.background = css;
  return probe.style.background; // the browser's own spelling of the colour, so the comparison does not depend on how it was written
};
const chipPos = (editor: Editor, state: string) => {
  let found = -1;
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "factChip" && node.attrs.state === state) found = pos;
  });
  return found;
};

describe("section workspace", () => {
  beforeEach(() => serve());
  afterEach(() => vi.unstubAllGlobals());

  it("renders the six chip states in six different colours, as the API says", async () => {
    serve(withAmber());
    await open();
    const seen = STATES.map((s) => chipEl(s).style.background);
    expect(new Set(seen).size).toBe(6);
    STATES.forEach((s) => expect(chipEl(s).style.background).toBe(colorOf(STATE_COLOR[s].background)));
    expect(chipEl("VERIFIED").textContent).toBe("36");
    expect(chipEl("UNTRACED").getAttribute("data-fact-id")).toBe("");
    expect(chipEl("MISMATCH").getAttribute("contenteditable")).toBe("false");
  });

  it("an amber (draft, not cross-checked) chip renders with its label and its value", async () => {
    serve(withAmber());
    await open();
    const amber = chipEl("DRAFT_UNCHECKED");
    expect(amber.textContent).toBe("40");
    expect(amber.getAttribute("title")).toContain(STATE_COLOR.DRAFT_UNCHECKED.label);
    expect(amber.getAttribute("title")).toContain("the cross-check did not trace this fact");
  });

  it("a planted mismatch chip is red and a verified one is green", async () => {
    await open();
    const rgb = (el: HTMLElement) => (el.style.background.match(/\d+/g) ?? []).map(Number);
    const [r, g, b] = rgb(chipEl("MISMATCH"));
    expect(r).toBeGreaterThan(g + 15);
    expect(r).toBeGreaterThan(b + 15);
    const [vr, vg, vb] = rgb(chipEl("VERIFIED"));
    expect(vg).toBeGreaterThan(vr);
    expect(vg).toBeGreaterThan(vb);
  });

  it("shows only the state the API sends (no state logic in the page)", async () => {
    const lying = JSON.parse(JSON.stringify(docFixture)) as SectionDoc;
    const chip = lying.blocks[2].content.find((c) => c.type === "chip" && c.state === "MISMATCH");
    if (chip && chip.type === "chip") chip.state = "VERIFIED"; // the value 21 still differs from "20" in its reason text, but the API said VERIFIED
    serve(lying);
    await open();
    expect(document.querySelectorAll('[data-fact-chip][data-state="MISMATCH"]').length).toBe(0);
    expect(document.querySelectorAll('[data-fact-chip][data-state="VERIFIED"]').length).toBe(2);
  });

  it("typing, pasting or pressing keys over a selected chip does nothing", async () => {
    const editor = await open();
    const before = JSON.stringify(editor.getJSON());
    const pos = chipPos(editor, "VERIFIED");
    act(() => {
      editor.view.dispatch(editor.state.tr.setSelection(NodeSelection.create(editor.state.doc, pos)));
    });
    expect(editor.state.selection).toBeInstanceOf(NodeSelection);
    const { from, to } = editor.state.selection;
    expect(editor.view.someProp("handleTextInput", (f) => f(editor.view, from, to, "9", () => editor.state.tr))).toBe(true);
    expect(editor.view.someProp("handlePaste", (f) => f(editor.view, new Event("paste") as ClipboardEvent, editor.state.doc.slice(0, 0)))).toBe(true);
    expect(editor.view.someProp("handleKeyDown", (f) => f(editor.view, new KeyboardEvent("keydown", { key: "7" })))).toBe(true);
    expect(JSON.stringify(editor.getJSON())).toBe(before);
    expect(chipEl("VERIFIED").textContent).toBe("36");
  });

  it("the same typing in plain prose is not blocked (control case)", async () => {
    const editor = await open();
    act(() => {
      editor.commands.setTextSelection(3);
    });
    expect(editor.view.someProp("handleTextInput", (f) => f(editor.view, 3, 3, "9", () => editor.state.tr))).toBeFalsy();
    expect(editor.view.someProp("handleKeyDown", (f) => f(editor.view, new KeyboardEvent("keydown", { key: "7" })))).toBeFalsy();
  });

  it("deleting a whole chip is allowed and the API's answer marks the section 'chip removed'", async () => {
    serve(docFixture as unknown as SectionDoc, (blocks, dry) => verdictFor(blocks, dry, { verdict: "FAIL", chip_removed: true, removed: ["F-VERIFIED"], problems: [{ code: "CHIP_REMOVED", block: "", message: "chip F-VERIFIED was removed" }] }));
    const editor = await open();
    const pos = chipPos(editor, "VERIFIED");
    act(() => {
      editor.view.dispatch(editor.state.tr.setSelection(NodeSelection.create(editor.state.doc, pos)));
      editor.commands.deleteSelection();
    });
    expect(document.querySelectorAll("[data-fact-chip]").length).toBe(4);
    expect((await screen.findByTestId("chip-removed")).textContent).toContain("Chip removed (blocker)");
    expect(posts[posts.length - 1].blocks[2].parts.filter((p) => p.t === "chip")).toHaveLength(3); // the page only sent the text; the API decided (the 4th number has no fact id, so it went as text)
  });

  it("sends every chip as a pointer: fact_id only, never a value, state or unit (a number with no fact id goes as text)", async () => {
    serve();
    const editor = await open();
    act(() => {
      editor.commands.insertContentAt(editor.state.doc.content.size - 2, " and so on");
    });
    await waitFor(() => expect(posts.length).toBeGreaterThan(0));
    const parts = posts.at(-1)!.blocks.flatMap((b) => b.parts);
    const chips = parts.filter((p) => p.t === "chip");
    expect(chips).toHaveLength(4);
    chips.forEach((p) => expect(Object.keys(p).sort()).toEqual(["fact_id", "t"]));
    parts.filter((p) => p.t === "text").forEach((p) => expect(Object.keys(p).sort()).toEqual(["t", "text"]));
    expect(JSON.stringify(posts.at(-1)!.blocks)).not.toMatch(/"value"|"state"|"unit"/);
  });

  it("a typed 12.5 in prose gets the untraced mark (the API decides, the page draws it)", async () => {
    const editor = await open();
    expect(document.querySelector(".untraced-mark")).toBeNull();
    act(() => {
      editor.commands.insertContentAt(editor.state.doc.content.size - 2, " 12.5");
    });
    await waitFor(() => expect(document.querySelector(".untraced-mark")).not.toBeNull());
    expect(document.querySelector(".untraced-mark")?.textContent).toBe("12.5");
    expect(posts.at(-1)?.dryRun).toBe(true);
    expect(JSON.stringify(posts.at(-1)?.blocks)).toContain("12.5");
  });

  it("text without digits gets no mark", async () => {
    const editor = await open();
    act(() => {
      editor.commands.insertContentAt(editor.state.doc.content.size - 2, " and so on");
    });
    await waitFor(() => expect(posts.length).toBeGreaterThan(0));
    expect(document.querySelector(".untraced-mark")).toBeNull();
  });

  it("save posts a real (not dry) request and shows the new draft folder", async () => {
    serve(docFixture as unknown as SectionDoc, (blocks, dry) => verdictFor(blocks, dry, { saved_folder: dry ? null : "drafts/run-aaaa/edit_1" }));
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Save as new draft" }));
    expect((await screen.findByTestId("saved")).textContent).toContain("drafts/run-aaaa/edit_1");
    expect(posts.at(-1)?.dryRun).toBe(false);
  });

  it("shows the outline (headings) and the checklist (gates and chips by state) from the API", async () => {
    await open();
    const outline = within(screen.getByLabelText("Outline"));
    expect(outline.getByText("Quality overall summary")).toBeInTheDocument();
    expect(outline.getByText("Stability")).toBeInTheDocument();
    const gates = Array.from(document.querySelectorAll(".gates li")).map((li) => li.textContent);
    expect(gates).toEqual(["a: pass", "b: pass", "c: fail"]);
    expect(document.querySelector('[data-state-count="MISMATCH"]')?.textContent).toContain("1");
  });

  it("keeps table rows as tab-separated text and uses a serif canvas", async () => {
    const editor = await open();
    expect(editor.getText()).toContain("Dissolution\tNLT x");
    expect(document.querySelector(".canvas .canvas-editor")).not.toBeNull();
  });
});

describe("dossier to workspace", () => {
  beforeEach(() => serve());
  afterEach(() => vi.unstubAllGlobals());

  it("clicking a section opens its workspace, and Back returns to the dossier", async () => {
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Open 2.3 Quality overall summary" }));
    await waitFor(() => expect(document.querySelectorAll("[data-fact-chip]").length).toBe(5));
    const asked = (fetch as unknown as { mock: { calls: [string][] } }).mock.calls.map((c) => String(c[0]));
    expect(asked.some((u) => u.endsWith("/sections/run-aaaa/doc"))).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Back to the dossier/ }));
    expect(await screen.findByText("3.2.P.5 Control of drug product")).toBeInTheDocument();
  });

  it("only sections get an Open button", async () => {
    render(<App />);
    await screen.findByText("3.2.P.5 Control of drug product");
    expect(screen.getAllByRole("button", { name: /^Open / })).toHaveLength(3);
  });
});
