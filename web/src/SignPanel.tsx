// The sign-off box of a section: the Sign button is disabled while the server lists any reason. The page never works out a reason; it shows the server's list and asks again after every try.
import { useCallback, useEffect, useState } from "react";
import { fetchSignBlockers, postSign } from "./api";
import type { SignBlockers, SignResult } from "./types";

type Load = { kind: "loading" } | { kind: "error"; message: string } | { kind: "ready"; check: SignBlockers };

export function SignPanel({ runId }: { runId: string }) {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [asking, setAsking] = useState(false);
  const [userId, setUserId] = useState("");
  const [password, setPassword] = useState("");
  const [meaning, setMeaning] = useState("approve");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null);

  const refresh = useCallback(() => {
    let live = true;
    fetchSignBlockers(runId)
      .then((check) => live && setLoad({ kind: "ready", check }))
      .catch((e: unknown) => live && setLoad({ kind: "error", message: e instanceof Error ? e.message : String(e) }));
    return () => {
      live = false;
    };
  }, [runId]);

  useEffect(() => refresh(), [refresh]);

  const check = load.kind === "ready" ? load.check : null;
  const allowed = check !== null && check.can_sign && check.blockers.length === 0 && !!check.record_sha256; // the server's answer, nothing else

  const confirm = () => {
    if (!check || !check.record_sha256) return;
    setBusy(true);
    postSign(runId, check.record_sha256, meaning, userId, password)
      .then((r: SignResult) => {
        const made = r.export.created ? `Export written: ${r.export.folder ?? ""}.` : `No export made: ${r.export.reason ?? "unknown reason"}.`;
        setOutcome({ ok: true, text: `Signed (ledger row ${r.ledger_seq}). ${made}` });
        setAsking(false);
      })
      .catch((e: unknown) => setOutcome({ ok: false, text: e instanceof Error ? e.message : String(e) }))
      .finally(() => {
        setPassword(""); // the password is not kept
        setBusy(false);
        refresh();
      });
  };

  return (
    <section aria-label="Sign-off" className="sign-panel">
      <h3>Sign-off</h3>
      {load.kind === "loading" && <p>Asking the server if this section can be signed...</p>}
      {load.kind === "error" && <p className="error" data-testid="sign-load-error">Could not ask the server if this section can be signed: {load.message}. Sign stays off.</p>}
      {check && check.blockers.length > 0 && (
        <div data-testid="sign-blockers">
          <p>Cannot be signed yet:</p>
          <ul className="sign-reasons" aria-label="Reasons the section cannot be signed">
            {check.blockers.map((b) => (
              <li key={b.code} data-reason={b.code}>
                <code>{b.code}</code> {b.message}
              </li>
            ))}
          </ul>
        </div>
      )}
      {check && check.blockers.length === 0 && check.can_sign && <p data-testid="sign-clear">The server lists no reason against signing.</p>}
      <button type="button" disabled={!allowed || busy} onClick={() => setAsking(true)}>
        Sign
      </button>
      {allowed && asking && (
        <form
          className="sign-form"
          onSubmit={(ev) => {
            ev.preventDefault();
            confirm();
          }}
        >
          <label>
            User id <input value={userId} onChange={(e) => setUserId(e.target.value)} autoComplete="username" />
          </label>
          <label>
            Password <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
          </label>
          <label>
            Meaning{" "}
            <select value={meaning} onChange={(e) => setMeaning(e.target.value)}>
              {(check?.meanings ?? ["approve"]).map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" disabled={busy || userId === "" || password === ""}>
            Confirm signature
          </button>
        </form>
      )}
      {outcome && (
        <p className={outcome.ok ? undefined : "error"} data-testid="sign-outcome">
          {outcome.text}
        </p>
      )}
    </section>
  );
}
