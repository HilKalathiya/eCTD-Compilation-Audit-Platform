// The dossier tree: one row per module / section / run, blockers first, with status chip, proof bar, checks and owner. It only shows what the API sends.
import { useState } from "react";
import type { DossierNode, Status } from "./types";

const RANK: Record<Status, number> = { BLOCKED: 0, NEEDS_REVIEW: 1, APPROVED: 2 };
const CHIP_TEXT: Record<Status, string> = { BLOCKED: "Blocked", NEEDS_REVIEW: "Needs review", APPROVED: "Approved" };

export function blockersFirst(nodes: DossierNode[]): DossierNode[] {
  return [...nodes].sort((a, b) => RANK[a.status] - RANK[b.status] || a.id.localeCompare(b.id));
}

export type OpenSection = (runId: string, title: string) => void;

function Row({ node, onOpen }: { node: DossierNode; onOpen?: OpenSection }) {
  const [open, setOpen] = useState(true);
  const kids = blockersFirst(node.children);
  const barWidth = node.proof_percent === "n/a" ? "0%" : node.proof_percent; // the API's own percent text, not worked out here
  return (
    <li>
      <div className={`row row-${node.kind} row-${node.status}`} data-testid="row" data-node-id={node.id}>
        <span className="name">
          {kids.length > 0 ? (
            <button type="button" className="toggle" aria-expanded={open} aria-label={`${open ? "Collapse" : "Expand"} ${node.label}`} onClick={() => setOpen(!open)}>
              {open ? "▾" : "▸"}
            </button>
          ) : (
            <span className="toggle-space" />
          )}
          <span className="label">{node.label}</span>
          {onOpen && node.kind === "section" && node.run_id && (
            <button type="button" className="open" aria-label={`Open ${node.label}`} onClick={() => onOpen(node.run_id as string, node.label)}>
              Open
            </button>
          )}
        </span>
        <span className={`chip chip-${node.status}`}>{CHIP_TEXT[node.status]}</span>
        <span className="proof" title="numbers traced to a source / numbers in the document">
          <span className="bar" aria-hidden="true">
            <span className="fill" style={{ width: barWidth }} />
          </span>
          <span className="score">{`${node.proof_score} (${node.proof_percent})`}</span>
        </span>
        <span className="checks" title="checks passed / checks run">{node.checks}</span>
        <span className="owner">{node.owner ?? "—"}</span>
      </div>
      {node.blockers.length > 0 && (
        <div className="blockers">
          Blockers:{" "}
          {node.blockers.map((code) => (
            <code key={code}>{code}</code>
          ))}
        </div>
      )}
      {open && kids.length > 0 && (
        <ul>
          {kids.map((child) => (
            <Row key={child.id} node={child} onOpen={onOpen} />
          ))}
        </ul>
      )}
    </li>
  );
}

export function DossierTree({ nodes, onOpen }: { nodes: DossierNode[]; onOpen?: OpenSection }) {
  return (
    <section aria-label="Dossier">
      <div className="head-row" aria-hidden="true">
        <span>Section</span>
        <span>Status</span>
        <span>Proof (traced numbers)</span>
        <span>Checks</span>
        <span>Owner</span>
      </div>
      <ul className="tree">
        {blockersFirst(nodes).map((node) => (
          <Row key={node.id} node={node} onOpen={onOpen} />
        ))}
      </ul>
    </section>
  );
}
