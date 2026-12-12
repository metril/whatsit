import { useUsage } from "../../api/query.ts";
import { Notice } from "../../components/Notice.tsx";
import { dollars } from "../../lib/money.ts";

/** This month's use against the limit, and who used what. */
export function UsagePanel() {
  const usage = useUsage();
  if (usage.isPending) return null;
  if (usage.isError) return <Notice tone="error">Could not read this month's use.</Notice>;
  const u = usage.data;
  const used = u.spent_usd + u.reserved_usd;
  const share = u.limit_usd ? Math.min(1, used / u.limit_usd) : 0;
  return (
    <div className="stack-s">
      <h3>This month</h3>
      {u.limit_usd === null ? (
        <p>{dollars(used)} used. No monthly limit is set.</p>
      ) : (
        <>
          <p>{dollars(used)} of {dollars(u.limit_usd)} this month</p>
          <div
            className="meter"
            role="meter"
            aria-label="Used this month"
            aria-valuemin={0}
            aria-valuemax={u.limit_usd}
            aria-valuenow={Number(used.toFixed(6))}
            aria-valuetext={`${dollars(used)} of ${dollars(u.limit_usd)}`}
          >
            <span style={{ width: `${share * 100}%` }} />
          </div>
        </>
      )}
      {u.reserved_usd > 0 && <p className="hint">{dollars(u.reserved_usd)} is held for photos being read.</p>}
      {u.unpriced_calls > 0 && (
        <p className="hint">
          {u.unpriced_calls} {u.unpriced_calls === 1 ? "call had" : "calls had"} no price and {u.unpriced_calls === 1 ? "is" : "are"} not counted. Add a price below.
        </p>
      )}
      {u.people.length > 0 && (
        <div className="ledger-wrap">
          <table className="ledger">
            <caption className="sr-only">Use this month, by person</caption>
            <thead>
              <tr><th scope="col">Person</th><th scope="col" className="num">Calls</th><th scope="col" className="num">Cost</th></tr>
            </thead>
            <tbody>
              {u.people.map((p) => (
                <tr key={p.name}>
                  <th scope="row">{p.name}</th>
                  <td className="num">{p.calls}</td>
                  <td className="num">{dollars(p.usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
