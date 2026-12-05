// The shapes of the answer from GET /dossier. Every score is a string made by the Python API; the page only shows them.
export type Status = "BLOCKED" | "NEEDS_REVIEW" | "APPROVED";

export interface DossierNode {
  id: string;
  label: string;
  kind: "module" | "section" | "run";
  status: Status;
  proof_score: string; // "traced/total", e.g. "65/66"
  proof_percent: string; // e.g. "98.5%", or "n/a" when there are no numbers
  checks: string; // "passed/total"
  owner: string | null;
  blockers: string[]; // reason codes
  run_id: string | null;
  children: DossierNode[];
}

export interface DossierResponse {
  dossier: DossierNode[];
  note: string;
}
