// The editor parts: FactChip (a number that is a locked pointer to a fact), BlockKind (remembers heading/paragraph/row) and UntracedMarks (red-underlines typed digits the API reported).
import { Extension, Node } from "@tiptap/core";
import { NodeSelection, Plugin, PluginKey } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";
import type { ChipState } from "./types";

// One colour per state. Colour is all the page decides: which state a chip has comes from the API.
export const STATE_COLOR: Record<ChipState, { background: string; color: string; label: string }> = {
  VERIFIED: { background: "#d6eedd", color: "#14532d", label: "Verified" },
  MISMATCH: { background: "#f8d4d6", color: "#7f1d1d", label: "Mismatch" },
  UNTRACED: { background: "#ffe3c2", color: "#7c3a00", label: "Untraced" },
  STALE: { background: "#fff3b0", color: "#5f4b00", label: "Stale" },
  HUMAN_REVIEW: { background: "#e5d9f7", color: "#3b1f6e", label: "Human review" },
  DRAFT_UNCHECKED: { background: "#ffc247", color: "#4a2f00", label: "Draft, not cross-checked" }, // amber: never green until the run's cross-check traced the fact
};

const isChipSelected = (state: { selection: unknown }): boolean => state.selection instanceof NodeSelection && state.selection.node.type.name === "factChip";

export const FactChip = Node.create({
  name: "factChip",
  group: "inline",
  inline: true,
  atom: true, // no cursor inside: its text cannot be edited
  selectable: true,
  draggable: false,

  addAttributes() {
    return {
      factId: { default: null },
      label: { default: "" },
      value: { default: "" },
      unit: { default: "" },
      state: { default: "UNTRACED" },
      reason: { default: "" },
    };
  },

  parseHTML() {
    return [{ tag: "span[data-fact-chip]" }];
  },

  renderHTML({ node }) {
    const state = node.attrs.state as ChipState;
    const look = STATE_COLOR[state] ?? STATE_COLOR.UNTRACED;
    return [
      "span",
      {
        "data-fact-chip": "",
        "data-state": state,
        "data-fact-id": node.attrs.factId ?? "",
        class: `fact-chip chip-state-${state}`,
        style: `background:${look.background};color:${look.color}`,
        title: `${look.label}${node.attrs.reason ? ": " + node.attrs.reason : ""}`,
        contenteditable: "false",
      },
      node.attrs.value as string,
    ];
  },

  renderText({ node }) {
    return node.attrs.value as string;
  },

  addProseMirrorPlugins() {
    // While a chip is selected, typing, pasting and dropping do nothing (by default typing would replace the chip). Backspace/Delete still remove the WHOLE chip.
    return [
      new Plugin({
        key: new PluginKey("chipLock"),
        props: {
          handleTextInput: (view) => isChipSelected(view.state),
          handlePaste: (view) => isChipSelected(view.state),
          handleDrop: () => false,
          handleKeyDown: (view, event) => {
            if (!isChipSelected(view.state)) return false;
            const printable = event.key.length === 1 && !event.ctrlKey && !event.metaKey;
            return printable || event.key === "Enter" || event.key === "Tab";
          },
        },
      }),
    ];
  },
});

// Remembers on each heading/paragraph whether it was a table row, so the saved draft keeps the kind of block.
export const BlockKind = Extension.create({
  name: "blockKind",
  addGlobalAttributes() {
    return [{ types: ["paragraph", "heading"], attributes: { blockType: { default: null, rendered: false } } }];
  },
});

export interface UntracedItem {
  block: string; // "p<index>" of the top-level block
  start: number;
  end: number;
  text: string;
}

export const untracedKey = new PluginKey<UntracedItem[]>("untraced");

// Draws a red wavy underline under the typed numbers the API reported as untraced. A range is drawn only if the text there still is the reported text.
export const UntracedMarks = Extension.create({
  name: "untracedMarks",
  addProseMirrorPlugins() {
    return [
      new Plugin<UntracedItem[]>({
        key: untracedKey,
        state: {
          init: () => [],
          apply: (tr, value) => (tr.getMeta(untracedKey) as UntracedItem[] | undefined) ?? value,
        },
        props: {
          decorations(state) {
            const items = untracedKey.getState(state) ?? [];
            const marks: Decoration[] = [];
            state.doc.forEach((node, offset, index) => {
              for (const it of items.filter((i) => i.block === `p${index}`)) {
                const from = offset + 1 + it.start;
                const to = offset + 1 + it.end;
                if (to <= offset + node.nodeSize - 1 && state.doc.textBetween(from, to, "", "⁣") === it.text) {
                  marks.push(Decoration.inline(from, to, { class: "untraced-mark", "data-untraced": it.text }));
                }
              }
            });
            return DecorationSet.create(state.doc, marks);
          },
        },
      }),
    ];
  },
});
