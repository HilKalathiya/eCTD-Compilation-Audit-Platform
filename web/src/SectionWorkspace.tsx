// The section workspace: the rendered section on a serif canvas in a Tiptap editor (every number is a locked fact chip), an outline and a checklist beside it. It shows what the API says; it decides nothing.
import type { Editor, JSONContent } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { EditorContent, useEditor } from "@tiptap/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchSectionDoc, postDraftText } from "./api";
import { NodeSelection } from "@tiptap/pm/state";
import { EvidencePanel } from "./EvidencePanel";
import { BlockKind, FactChip, STATE_COLOR, UntracedMarks, untracedKey } from "./FactChip";
import { SignPanel } from "./SignPanel";
import type { ChipState, DocBlock, DraftBlock, DraftChip, DraftPart, DraftVerdict, PanelChip, SectionDoc } from "./types";

const STATES: ChipState[] = ["VERIFIED", "MISMATCH", "UNTRACED", "STALE", "HUMAN_REVIEW", "DRAFT_UNCHECKED"];

export function toDoc(blocks: DocBlock[]): JSONContent {
  return {
    type: "doc",
    content: blocks.map((b) => {
      const content: JSONContent[] = b.content.flatMap((c): JSONContent[] =>
        c.type === "text"
          ? c.text === ""
            ? []
            : [{ type: "text", text: c.text }]
          : [{ type: "factChip", attrs: { factId: c.fact_id, label: c.label, value: c.value, unit: c.unit, state: c.state, reason: c.reason } }],
      );
      const head = b.type === "heading" ? { type: "heading", attrs: { level: Number(b.level) || 1, blockType: "heading" } } : { type: "paragraph", attrs: { blockType: b.type } };
      return content.length > 0 ? { ...head, content } : head;
    }),
  };
}

export function toBlocks(editor: Editor): DraftBlock[] {
  const out: DraftBlock[] = [];
  editor.state.doc.forEach((node, _offset, index) => {
    const parts: DraftPart[] = [];
    const addText = (text: string) => {
      const last = parts[parts.length - 1];
      if (last && last.t === "text") last.text += text;
      else parts.push({ t: "text", text });
    };
    node.forEach((child) => {
      if (child.isText) {
        addText(child.text ?? "");
      } else if (child.type.name === "factChip") {
        const factId = child.attrs.factId as string | null;
        // A chip is a pointer: only its fact id leaves the page. A number with no fact id is not a pointer, so it goes as plain text and the API checks its digits.
        if (factId) parts.push({ t: "chip", fact_id: factId });
        else addText(String(child.attrs.value ?? ""));
      }
    });
    const type = node.type.name === "heading" ? "heading" : node.attrs.blockType === "row" ? "row" : "paragraph";
    out.push({ id: `p${index}`, type, parts });
  });
  return out;
}

interface Props {
  runId: string;
  title: string;
  onBack: () => void;
  debounceMs?: number;
  onEditor?: (editor: Editor) => void;
}

type Load = { kind: "loading" } | { kind: "error"; message: string } | { kind: "ready"; doc: SectionDoc };

export function SectionWorkspace(props: Props) {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  useEffect(() => {
    let live = true;
    fetchSectionDoc(props.runId)
      .then((doc) => live && setLoad({ kind: "ready", doc }))
      .catch((e: unknown) => live && setLoad({ kind: "error", message: e instanceof Error ? e.message : String(e) }));
    return () => {
      live = false;
    };
  }, [props.runId]);

  return (
    <div className="workspace-page">
      <p>
        <button type="button" onClick={props.onBack}>
          ← Back to the dossier
        </button>
      </p>
      <h2 className="workspace-title">{props.title}</h2>
      {load.kind === "loading" && <p role="status">Loading the section...</p>}
      {load.kind === "error" && (
        <p role="alert" className="error">
          Could not load the section: {load.message}.
        </p>
      )}
      {load.kind === "ready" && <Workspace {...props} doc={load.doc} />}
    </div>
  );
}

function Workspace({ runId, doc, debounceMs = 350, onEditor }: Props & { doc: SectionDoc }) {
  const [verdict, setVerdict] = useState<DraftVerdict | null>(null);
  const [draftChips, setDraftChips] = useState<DraftChip[] | null>(null); // the chips of the last draft answer: when there is one, the checklist counts THEM (counting only; the states are the API's)
  const [outline, setOutline] = useState<{ level: number; text: string; pos: number }[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [panel, setPanel] = useState<PanelChip | null>(null);
  const [fixing, setFixing] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const seq = useRef(0);
  const editorRef = useRef<Editor | null>(null);

  const readOutline = (ed: Editor) => {
    const heads: { level: number; text: string; pos: number }[] = [];
    ed.state.doc.forEach((node, offset) => {
      if (node.type.name === "heading") heads.push({ level: node.attrs.level as number, text: node.textContent, pos: offset + 1 });
    });
    setOutline(heads);
  };

  const check = useCallback(
    (ed: Editor) => {
      const mine = ++seq.current;
      postDraftText(runId, toBlocks(ed), true)
        .then((v) => {
          if (mine !== seq.current || ed.isDestroyed) return;
          setVerdict(v);
          if (v.chips) setDraftChips(v.chips);
          setProblem(null);
          ed.view.dispatch(ed.state.tr.setMeta(untracedKey, v.untraced.map((u) => ({ block: u.block, start: Number(u.start), end: Number(u.end), text: u.text }))));
        })
        .catch((e: unknown) => setProblem(e instanceof Error ? e.message : String(e)));
    },
    [runId],
  );

  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        bold: false, italic: false, strike: false, code: false, codeBlock: false, blockquote: false, bulletList: false, orderedList: false, listItem: false,
        horizontalRule: false, underline: false, link: false, heading: { levels: [1, 2, 3] },
      }),
      FactChip,
      BlockKind,
      UntracedMarks,
    ],
    content: toDoc(doc.blocks),
    editorProps: { attributes: { class: "canvas-editor", role: "textbox", "aria-label": "Section text", "aria-multiline": "true" } },
    onUpdate: ({ editor: ed }) => {
      readOutline(ed);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => check(ed), debounceMs);
    },
    onSelectionUpdate: ({ editor: ed }) => {
      // Clicking (or arrowing onto) a chip opens its source in the side panel. Any state can be opened; the panel only shows what the API says.
      const sel = ed.state.selection;
      if (sel instanceof NodeSelection && sel.node.type.name === "factChip") {
        const a = sel.node.attrs;
        setPanel({ factId: (a.factId as string | null) || null, label: a.label as string, value: a.value as string, unit: a.unit as string, state: a.state as ChipState, reason: a.reason as string });
      }
    },
  });

  // "Use source value": save the same chips (fact ids only) as a NEW draft; the API reads every value from the fact store and answers with them.
  const useSource = (factId: string) => {
    if (!editor) return;
    setFixing(true);
    postDraftText(runId, toBlocks(editor), false)
      .then((v) => {
        setVerdict(v);
        if (v.chips) setDraftChips(v.chips);
        setProblem(null);
        const answers = v.chips ?? [];
        let index = 0;
        const tr = editor.state.tr;
        const shown: { chip: PanelChip | null } = { chip: null };
        editor.state.doc.descendants((node, pos) => {
          if (node.type.name !== "factChip" || !node.attrs.factId) return;
          const c = answers[index++];
          if (c && c.fact_id === factId && c.fact_id === node.attrs.factId) {
            const attrs = { ...node.attrs, value: c.value, unit: c.unit, state: c.state, reason: c.reason };
            tr.setNodeMarkup(pos, undefined, attrs);
            shown.chip = { factId, label: node.attrs.label as string, value: c.value, unit: c.unit, state: c.state, reason: c.reason };
          }
        });
        if (shown.chip) {
          tr.setMeta("preventUpdate", true); // the saved answer stays on screen; the draft is already checked
          editor.view.dispatch(tr);
          setPanel(shown.chip);
        }
      })
      .catch((e: unknown) => setProblem(e instanceof Error ? e.message : String(e)))
      .finally(() => setFixing(false));
  };

  useEffect(() => {
    if (!editor) return;
    editorRef.current = editor;
    readOutline(editor);
    onEditor?.(editor);
  }, [editor, onEditor]);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const save = () => {
    if (!editor) return;
    postDraftText(runId, toBlocks(editor), false)
      .then((v) => {
        setVerdict(v);
        if (v.chips) setDraftChips(v.chips);
        setProblem(null);
      })
      .catch((e: unknown) => setProblem(e instanceof Error ? e.message : String(e)));
  };

  // Counts of the view that is shown: the last draft answer, else the run's own document. Only counting here, never deciding a state.
  const counts: Record<ChipState, string> = draftChips
    ? (Object.fromEntries(STATES.map((s) => [s, String(draftChips.filter((c) => c.state === s).length)])) as Record<ChipState, string>)
    : doc.checklist.chips;

  return (
    <div className={panel ? "workspace with-panel" : "workspace"}>
      <aside className="side" aria-label="Outline and checklist">
        <section aria-label="Outline">
          <h3>Outline</h3>
          <ul className="outline">
            {outline.map((h, i) => (
              <li key={i} style={{ paddingLeft: `${(h.level - 1) * 0.9}rem` }}>
                <button type="button" className="link" onClick={() => editor?.chain().focus().setTextSelection(h.pos).run()}>
                  {h.text}
                </button>
              </li>
            ))}
          </ul>
        </section>
        <section aria-label="Checklist">
          <h3>Checklist</h3>
          <h4>Gates of the run</h4>
          <ul className="gates">
            {Object.entries(doc.checklist.gates).map(([gate, result]) => (
              <li key={gate} data-gate={gate} data-result={result}>
                {gate}: {result}
              </li>
            ))}
            {Object.keys(doc.checklist.gates).length === 0 && <li>no gate results saved</li>}
          </ul>
          <h4>Numbers by state</h4>
          <ul className="chip-counts">
            {STATES.map((s) => (
              <li key={s} data-state-count={s}>
                <span className="swatch" style={{ background: STATE_COLOR[s].background }} aria-hidden="true" />
                {STATE_COLOR[s].label}: <strong>{counts[s]}</strong>
              </li>
            ))}
          </ul>
          <h4>Your edit</h4>
          {problem && (
            <p role="alert" className="error">
              Could not check the text: {problem}
            </p>
          )}
          {verdict === null && !problem && <p>No edit checked yet.</p>}
          {verdict && (
            <div data-verdict={verdict.verdict}>
              <p>
                Check of your text: <strong>{verdict.verdict}</strong>
              </p>
              {verdict.chip_removed && (
                <p role="alert" className="error" data-testid="chip-removed">
                  Chip removed (blocker): {verdict.removed.join(", ")}
                </p>
              )}
              <ul className="problems">
                {verdict.problems.map((p, i) => (
                  <li key={i}>
                    <code>{p.code}</code> {p.message}
                  </li>
                ))}
              </ul>
              {verdict.saved_folder && <p data-testid="saved">Saved as a new draft: {verdict.saved_folder}</p>}
            </div>
          )}
          <button type="button" onClick={save} disabled={!editor}>
            Save as new draft
          </button>
        </section>
        <SignPanel runId={runId} />
      </aside>
      <article className="canvas" aria-label="Section canvas">
        <EditorContent editor={editor} />
      </article>
      <EvidencePanel runId={runId} chip={panel} onClose={() => setPanel(null)} onUseSource={useSource} busy={fixing} />
    </div>
  );
}
