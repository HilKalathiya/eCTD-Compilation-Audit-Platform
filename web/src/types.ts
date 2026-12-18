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

// ---- the section workspace (GET /sections/{run}/doc, POST /sections/{run}/draft-text). The state of every chip is decided by the API, never here. ----
export type ChipState = "VERIFIED" | "MISMATCH" | "UNTRACED" | "STALE" | "HUMAN_REVIEW" | "DRAFT_UNCHECKED";

export interface DocText {
  type: "text";
  text: string;
}

export interface DocChip {
  type: "chip";
  fact_id: string | null;
  label: string;
  value: string;
  unit: string;
  state: ChipState;
  reason: string;
}

export interface DocBlock {
  id: string;
  type: "heading" | "paragraph" | "row";
  level: string; // "1".."3" for headings, "0" otherwise
  human_review: boolean;
  linked_facts: string[];
  content: (DocText | DocChip)[];
}

export interface SectionDoc {
  run_id: string;
  blocks: DocBlock[];
  checklist: { gates: Record<string, string>; chips: Record<ChipState, string> };
  note: string;
}

/** A text part carries `text` only; a chip carries `fact_id` only (a pointer: the API refuses any value, state or unit). */
export type DraftPart = { t: "text"; text: string } | { t: "chip"; fact_id: string };

export interface DraftBlock {
  id: string;
  type: "heading" | "paragraph" | "row";
  parts: DraftPart[];
}

export interface DraftVerdict {
  run_id: string;
  dry_run: boolean;
  verdict: "PASS" | "FAIL";
  problems: { code: string; block: string; message: string }[];
  untraced: { block: string; start: string; end: string; text: string }[]; // offsets in the block text, a chip counting as one character
  chip_removed: boolean;
  removed: string[];
  saved_folder: string | null;
  chips?: DraftChip[]; // the chips of the draft in order, values read from the run's fact store by the API
  note: string;
}

/** A chip of a saved draft: the VALUE comes from the API (read from the fact store); the page never sends one. */
export interface DraftChip {
  fact_id: string;
  value: string;
  unit: string;
  state: ChipState;
  reason: string;
}

// ---- the evidence panel (GET /evidence/{fact_id}) ----
export interface EvidenceCsv {
  kind: "csv_row";
  fact_id: string;
  file: string;
  row: string;
  header: string[];
  cells: string[];
  highlight: string; // the column name
  highlight_index: string;
  cell_text: string;
  cell_equals_fact: "true" | "false" | null;
  check?: "PASS" | "CHECK_FAILED"; // T-093: the API's own check of the lit cell (shown, never decided here)
  check_reason?: string;
  derived_from: string | null;
}

export interface PdfBox {
  x0: string;
  y0: string;
  x1: string;
  y1: string;
}

export interface EvidencePdf {
  kind: "pdf";
  fact_id: string;
  file: string;
  file_id: string;
  page: string;
  box: PdfBox | null; // null = no box is stored, never guessed
  check?: "PASS" | "CHECK_FAILED";
  check_reason?: string;
}

export interface EvidenceNone {
  kind: "none";
  fact_id: string;
  reason: string;
}

export type Evidence = EvidenceCsv | EvidencePdf | EvidenceNone;

/** The chip the panel is showing (what the editor knows of it). */
export interface PanelChip {
  factId: string | null;
  label: string;
  value: string;
  unit: string;
  state: ChipState;
  reason: string;
}

// ---- sign-off (GET /sign-blockers/{run}, POST /sign). The server works out the reasons; the page only lists them and disables the button. ----
export interface SignReason {
  code: string; // e.g. CHIP_MISMATCH, REVIEW_OPEN, DOCX_CHANGED
  message: string;
}

export interface SignBlockers {
  run_id: string;
  can_sign: boolean;
  blockers: SignReason[];
  record_sha256: string | null;
  meanings: string[];
  note: string;
}

export interface SignResult {
  signed: boolean;
  ledger_seq: string;
  export: { created: boolean; folder?: string; manifest_sha256?: string; reason?: string };
}

export interface DossierResponse {
  dossier: DossierNode[];
  note: string;
}

// ---- the review queue (POST /review/{run}/session). Risk, order, blind entry and the wrong "challenge" values are all decided by the API; the page only shows and sorts by `risk`. ----
export interface ReviewItem {
  item_id: string; // an opaque reference, new in every session (T-098): never a fact id
  kind: "fact" | "number";
  label: string;
  unit: string;
  value: string | null; // null for a blind item: the page never gets the system's value
  reasons: string[];
  risk: string; // an integer written as text
  blind: boolean;
  location: { file: string; locator: string; page: string };
  decision: "accept" | "reject" | null;
}

export interface ReviewSession {
  run_id: string;
  session_id: string;
  items: ReviewItem[];
  count: string;
  note: string;
}

export interface ReviewSummary {
  result: "PASS" | "FAIL"; // decided by the API; it is all the page gets (T-099: no counts, so a score cannot be used to find the planted values)
}
