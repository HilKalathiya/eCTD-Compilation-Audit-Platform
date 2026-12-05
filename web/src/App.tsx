// The one page: a header and the dossier tree, loaded from the local API.
import { useEffect, useState } from "react";
import { fetchDossier } from "./api";
import { DossierTree } from "./DossierTree";
import type { DossierResponse } from "./types";

type State = { kind: "loading" } | { kind: "error"; message: string } | { kind: "ready"; data: DossierResponse };

export default function App() {
  const [state, setState] = useState<State>({ kind: "loading" });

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
        {state.kind === "loading" && <p role="status">Loading the dossier...</p>}
        {state.kind === "error" && (
          <p role="alert" className="error">
            Could not load the dossier: {state.message}. Is the API running (python -m ectd_engine.api serve)?
          </p>
        )}
        {state.kind === "ready" && (
          <>
            {state.data.dossier.length === 0 ? <p>No runs in the ledger yet.</p> : <DossierTree nodes={state.data.dossier} />}
            <p className="note">{state.data.note}</p>
          </>
        )}
      </main>
    </div>
  );
}
