// The review queue page: only items that need a human, riskiest first. A blind item shows where to look but never the value. The page decides nothing: risk, blind and the planted wrong values all come from the API.
import { useState } from "react";
import { blindEntry, decideItem, finishReview, startReview } from "./api";
import type { ReviewItem, ReviewSummary } from "./types";

/** The only thing done here with the risk: sort by it (high first), ties by item id so the order is stable. */
export function sortByRisk(items: ReviewItem[]): ReviewItem[] {
  return [...items].sort((a, b) => Number(b.risk) - Number(a.risk) || (a.item_id < b.item_id ? -1 : a.item_id > b.item_id ? 1 : 0));
}

interface Props {
  runId: string;
  title: string;
  onBack: () => void;
}

export function ReviewQueue(props: Props) {
  const [userId, setUserId] = useState("");
  const [password, setPassword] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [items, setItems] = useState<ReviewItem[]>([]);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [matched, setMatched] = useState<Record<string, boolean>>({});
  const [message, setMessage] = useState<Record<string, string>>({});
  const [summary, setSummary] = useState<ReviewSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  const guard = async (action: () => Promise<void>) => {
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const start = () =>
    guard(async () => {
      const session = await startReview(props.runId, userId.trim(), password);
      setPassword(""); // the password is not kept once the API has checked it
      setSessionId(session.session_id);
      setItems(session.items);
    });

  const decide = (item: ReviewItem, action: "accept" | "reject") =>
    guard(async () => {
      await decideItem(props.runId, sessionId as string, item.item_id, action);
      setItems((all) => all.map((i) => (i.item_id === item.item_id ? { ...i, decision: action } : i)));
    });

  const check = (item: ReviewItem) =>
    guard(async () => {
      const answer = await blindEntry(props.runId, sessionId as string, item.item_id, typed[item.item_id] ?? "");
      setMatched((m) => ({ ...m, [item.item_id]: answer.match }));
      setMessage((m) => ({ ...m, [item.item_id]: answer.match ? "Matches." : `Does not match. Tries left: ${answer.tries_left}.` }));
    });

  const finish = () =>
    guard(async () => {
      setSummary(await finishReview(props.runId, sessionId as string));
    });

  const sorted = sortByRisk(items);
  const open = items.filter((i) => i.decision === null).length;

  return (
    <section className="review">
      <button type="button" onClick={props.onBack}>
        Back
      </button>
      <h2>Review queue: {props.title}</h2>
      {!sessionId && (
        <p>
          <label>
            Your user id <input value={userId} onChange={(e) => setUserId(e.target.value)} />
          </label>{" "}
          <label>
            Password <input type="password" autoComplete="off" value={password} onChange={(e) => setPassword(e.target.value)} />
          </label>{" "}
          <button type="button" onClick={start} disabled={userId.trim() === "" || password === ""}>
            Start review
          </button>
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {sessionId && sorted.length === 0 && <p>Nothing needs a human: every number is verified.</p>}
      {sessionId && sorted.length > 0 && (
        <ol className="queue">
          {sorted.map((item) => (
            <li key={item.item_id} data-testid="queue-item" data-item-id={item.item_id} className={`queue-item ${item.decision ?? ""}`}>
              <strong>{item.label || (item.kind === "number" ? "number without a fact id" : "item")}</strong> <span className="risk">risk {item.risk}</span>{" "}
              {item.reasons.map((r) => (
                <code key={r} className="reason">
                  {r}
                </code>
              ))}
              <div className="where">
                Source: {item.location.file || "unknown"} {item.location.locator} {item.location.page && `page ${item.location.page}`}
              </div>
              {item.blind ? (
                <div className="blind">
                  <label>
                    Type the value from the source <input aria-label={`Typed value for ${item.label || "item"}`} value={typed[item.item_id] ?? ""} onChange={(e) => setTyped((t) => ({ ...t, [item.item_id]: e.target.value }))} disabled={item.decision !== null} />
                  </label>{" "}
                  <button type="button" onClick={() => check(item)} disabled={item.decision !== null}>
                    Check entry
                  </button>{" "}
                  <span role="status">{message[item.item_id] ?? ""}</span>
                </div>
              ) : (
                <div className="shown">
                  Shown value: <b>{item.value}</b> {item.unit}
                </div>
              )}
              {item.decision ? (
                <span className="done">{item.decision === "accept" ? "Accepted" : "Rejected"}</span>
              ) : (
                <>
                  <button type="button" onClick={() => decide(item, "accept")} disabled={item.blind && !matched[item.item_id]}>
                    Accept
                  </button>{" "}
                  <button type="button" onClick={() => decide(item, "reject")}>
                    Reject
                  </button>
                </>
              )}
            </li>
          ))}
        </ol>
      )}
      {sessionId && !summary && (
        <p>
          <button type="button" onClick={finish} disabled={open > 0}>
            Finish review
          </button>
        </p>
      )}
      {summary && (
        <p role="status">
          Challenges caught {summary.challenges} · Wrong rejections {summary.wrong_rejections} · <strong>{summary.result}</strong>
        </p>
      )}
    </section>
  );
}
