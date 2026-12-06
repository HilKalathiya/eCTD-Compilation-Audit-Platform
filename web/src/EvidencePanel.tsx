// The evidence side panel: shows where one chip's number comes from (the exact CSV row with the cell highlighted, or the PDF page with a box) and, for a MISMATCH chip, the one-click "Use source value". It decides nothing.
import { lazy, Suspense, useEffect, useState } from "react";
import { EvidenceError, fetchEvidence } from "./api";
import { STATE_COLOR } from "./FactChip";
import type { Evidence, PanelChip } from "./types";

const PdfView = lazy(() => import("./PdfView")); // PDF.js is loaded only when a PDF page is shown

interface Props {
  runId: string;
  chip: PanelChip | null;
  onClose: () => void;
  onUseSource?: (factId: string) => void;
  busy?: boolean;
}

type Load = { kind: "idle" } | { kind: "loading" } | { kind: "error"; code: string; message: string } | { kind: "ready"; evidence: Evidence };

export function EvidencePanel({ runId, chip, onClose, onUseSource, busy }: Props) {
  const [load, setLoad] = useState<Load>({ kind: "idle" });
  const factId = chip?.factId ?? null;
  useEffect(() => {
    if (!factId) {
      setLoad({ kind: "idle" });
      return;
    }
    let live = true;
    setLoad({ kind: "loading" });
    fetchEvidence(factId, runId)
      .then((evidence) => live && setLoad({ kind: "ready", evidence }))
      .catch((e: unknown) => live && setLoad(e instanceof EvidenceError ? { kind: "error", code: e.code, message: e.message } : { kind: "error", code: "ERROR", message: e instanceof Error ? e.message : String(e) }));
    return () => {
      live = false;
    };
  }, [factId, runId]);

  if (!chip) return null;
  const look = STATE_COLOR[chip.state] ?? STATE_COLOR.UNTRACED;
  return (
    <aside className="evidence-panel" aria-label="Evidence">
      <p>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </p>
      <h3>Source of this number</h3>
      <p>
        <span className="fact-chip" style={{ background: look.background, color: look.color }} data-testid="panel-chip">
          {chip.value}
        </span>{" "}
        <strong>{look.label}</strong>
        {chip.reason ? <span> – {chip.reason}</span> : null}
      </p>
      {!factId && <p data-testid="no-source">No source: this number has no fact id.</p>}
      {factId && load.kind === "loading" && <p role="status">Opening the source...</p>}
      {factId && load.kind === "error" && (
        <p role="alert" className="error" data-code={load.code}>
          {load.code === "SOURCE_CHANGED" ? "Source changed: " : "Could not open the source: "}
          {load.message}
        </p>
      )}
      {factId && load.kind === "ready" && <Source evidence={load.evidence} />}
      {factId && load.kind === "ready" && load.evidence.kind !== "none" && load.evidence.check && (
        <p data-testid="highlight-check" data-check={load.evidence.check}>
          Highlight check: <strong>{load.evidence.check === "PASS" ? "passed" : "FAILED"}</strong> {load.evidence.check_reason ? `– ${load.evidence.check_reason}` : ""}
        </p>
      )}
      {chip.state === "MISMATCH" && factId && onUseSource && (
        <p>
          <button type="button" onClick={() => onUseSource(factId)} disabled={busy}>
            Use source value
          </button>
        </p>
      )}
    </aside>
  );
}

function Source({ evidence }: { evidence: Evidence }) {
  if (evidence.kind === "none") return <p data-testid="no-source">No source: {evidence.reason}.</p>;
  if (evidence.kind === "pdf") {
    return (
      <div data-testid="pdf-source">
        <p>
          {evidence.file}, page {evidence.page}
          {evidence.box ? "" : " – page only, no box stored"}
        </p>
        <Suspense fallback={<p role="status">Loading the PDF viewer...</p>}>
          <PdfView fileId={evidence.file_id} page={Number(evidence.page)} box={evidence.box} />
        </Suspense>
      </div>
    );
  }
  const at = Number(evidence.highlight_index);
  return (
    <div data-testid="csv-source">
      <p>
        {evidence.file}, row {evidence.row}
        {evidence.derived_from ? ` (read from ${evidence.derived_from})` : ""}
      </p>
      <table className="source-table">
        <thead>
          <tr>
            {evidence.header.map((h, i) => (
              <th key={i}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            {evidence.cells.map((c, i) => (
              <td key={i} className={i === at ? "source-hit" : undefined} data-highlight={i === at ? "true" : undefined}>
                {c}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}
