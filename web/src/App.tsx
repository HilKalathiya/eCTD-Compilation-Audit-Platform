// The one page: a header and the dossier tree, loaded from the local API.
import { useEffect, useState } from "react";
import { fetchDossier } from "./api";
import { DossierTree } from "./DossierTree";
import { ReviewQueue } from "./ReviewQueue";
import { SectionWorkspace } from "./SectionWorkspace";
import type { DossierResponse } from "./types";

type State = { kind: "loading" } | { kind: "error"; message: string } | { kind: "ready"; data: DossierResponse };

export default function App() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [open, setOpen] = useState<{ runId: string; title: string } | null>(null);
  const [reviewing, setReviewing] = useState(false);

  useEffect(() => {
    let live = true;
    fetchDossier()
      .then((data) => live && setState({ kind: "ready", data }))
      .catch((error: unknown) => live && setState({ kind: "error", message: error instanceof Error ? error.message : String(error) }));
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="page">
      <header className="top">
        <h1>eCTD Evidence Engine</h1>
        <p>Dossier view: which sections are proven, which are blocked, and who owns them.</p>
      </header>
      <main>
        {open && !reviewing && (
          <>
            <button type="button" onClick={() => setReviewing(true)}>
              Review queue
            </button>
            <SectionWorkspace runId={open.runId} title={open.title} onBack={() => setOpen(null)} />
          </>
        )}
        {open && reviewing && <ReviewQueue runId={open.runId} title={open.title} onBack={() => setReviewing(false)} />}
        {!open && state.kind === "loading" && <p role="status">Loading the dossier...</p>}
        {!open && state.kind === "error" && (
          <p role="alert" className="error">
            Could not load the dossier: {state.message}. Is the API running (python -m ectd_engine.api serve)?
          </p>
        )}
        {!open && state.kind === "ready" && (
          <>
            {state.data.dossier.length === 0 ? <p>No runs in the ledger yet.</p> : <DossierTree nodes={state.data.dossier} onOpen={(runId, title) => setOpen({ runId, title })} />}
            <p className="note">{state.data.note}</p>
          </>
        )}
      </main>
    </div>
  );
}
