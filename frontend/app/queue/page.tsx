"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { QueueTable } from "@/components/queue-table";
import { Button, Card, ErrorBox, Loading, PageHeader, RefreshControl, Tabs, useTabParam } from "@/components/ui";
import { api, type BatchJob } from "@/lib/api";
import { useLive } from "@/lib/useLive";
import { can } from "@/lib/access";
import { useAuth } from "@/lib/auth";

const VIEWS = ["open", "closed"] as const;
type View = (typeof VIEWS)[number];
const STATUSES: Record<View, string[]> = {
  open: ["", "new", "awaiting_review", "escalated"],
  closed: ["", "approved", "closed"],
};
const RISKS = ["", "high", "medium", "low"];

export default function QueuePage() {
  const { user } = useAuth();
  const [view, setViewRaw] = useTabParam<View>(VIEWS, "open");
  const [status, setStatus] = useState("");
  const setView = (v: View) => {
    setViewRaw(v);
    setStatus(""); // statuses differ between the tabs
  };
  const [risk, setRisk] = useState("");
  const [starting, setStarting] = useState(false);
  const [job, setJob] = useState<BatchJob | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [mock, setMock] = useState<boolean | null>(null);
  const [lastRun, setLastRun] = useState<{ triaged: number; errors: number } | null>(null);
  const [stopped, setStopped] = useState<BatchJob | null>(null);
  // Finished cases (approved or closed) leave the open queue and live in the Closed tab.
  const live = useLive(async () => {
    const other: View = view === "open" ? "closed" : "open";
    const [list, otherCount] = await Promise.all([
      api.complaints({ view, status, risk, limit: "100" }),
      api.complaints({ view: other, risk, limit: "1" }),
    ]);
    return { ...list, counts: { [view]: list.total, [other]: otherCount.total } as Record<View, number> };
  }, [view, status, risk]);
  const rows = live.data?.items ?? null;
  const total = live.data?.total ?? 0;
  const counts = live.data?.counts;
  const error = rows ? null : live.error; // a batch problem is shown above the table, never instead of it
  const load = live.refresh;
  const running = job?.status === "running";
  const busy = starting || running;
  // The batch runs on the server, so leaving this page does not stop it. On every visit we ask
  // the server whether one is running and follow it until it finishes.
  const watching = useRef<string | null>(null); // id of a running batch this visit has seen
  const lastDone = useRef(0);

  const follow = useCallback(
    (j: BatchJob | null) => {
      setJob(j);
      if (!j) return;
      if (j.status === "running") {
        if (watching.current !== j.id) {
          watching.current = j.id;
          lastDone.current = j.done + j.failed;
        }
        if (j.done + j.failed > lastDone.current) {
          lastDone.current = j.done + j.failed;
          load(); // show cases in the queue as they finish
        }
      } else if (watching.current === j.id) {
        watching.current = null; // it finished while this page was open
        if (j.status === "stopped") {
          setStopped(j);
        } else {
          setLastRun({ triaged: j.done, errors: j.failed });
          const failed = j.errors.filter((e) => e.error);
          if (failed.length) setBatchError(`${failed.length} complaint(s) failed: ${failed[0].error}`);
        }
        load();
      }
    },
    [load],
  );

  useEffect(() => {
    api
      .currentTriageBatch()
      .then((j) => {
        follow(j);
        // A batch that stopped on quota while you were on another page: still tell you, for 10 minutes.
        const age = j?.finished_at ? Date.now() - new Date(j.finished_at).getTime() : Infinity;
        if (j?.status === "stopped" && age < 10 * 60 * 1000) setStopped(j);
      })
      .catch(() => {});
  }, [follow]);
  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => {
      api.currentTriageBatch().then(follow).catch(() => {}); // a missed poll is retried 2 s later
    }, 2000);
    return () => window.clearInterval(id);
  }, [running, follow]);
  useEffect(() => {
    if (!lastRun) return;
    const id = window.setTimeout(() => setLastRun(null), 10000);
    return () => window.clearTimeout(id);
  }, [lastRun]);
  useEffect(() => {
    api.health().then((h) => setMock(h.mock_llm)).catch(() => {});
  }, []);

  const runBatch = async () => {
    setStarting(true);
    try {
      setBatchError(null);
      setLastRun(null);
      setStopped(null);
      const j = await api.startTriageBatch(10);
      if (j.total === 0) {
        setJob(j);
        setLastRun({ triaged: 0, errors: 0 });
      } else {
        follow(j);
      }
    } catch (e) {
      setBatchError(String(e));
    } finally {
      setStarting(false);
    }
  };

  const finished = job ? job.done + job.failed : 0;
  const pct = job && job.total ? Math.round((finished / job.total) * 100) : 0;

  return (
    <>
      <PageHeader
        title="Triage Queue"
        subtitle="AI-triaged complaints, most urgent first. Every reply needs analyst approval."
        actions={
          <div className="flex flex-wrap items-center gap-3">
            <RefreshControl updatedAt={live.updatedAt} loading={live.loading} onRefresh={load} />
            {can.triage(user?.role) && (
              <Button onClick={runBatch} busy={busy}>
                {running && job
                  ? `Agents triaging… ${finished} of ${job.total} done`
                  : starting
                    ? "Starting agents…"
                    : "Triage next 10 incoming"}
              </Button>
            )}
          </div>
        }
      />
      {running && job && (
        <div className="mb-4 rounded-md border border-navy/30 bg-navy-light px-3 py-2 text-sm text-navy-dark" role="status" aria-live="polite">
          <div className="flex items-center gap-2">
            <span className="tiq-blink h-2.5 w-2.5 rounded-full bg-navy" aria-hidden="true" />
            <span>
              Agents are triaging {job.total} complaint{job.total === 1 ? "" : "s"} (started by {job.started_by}):{" "}
              <strong>{finished} of {job.total} done</strong>
              {job.failed ? `, ${job.failed} failed` : ""}. You can leave this page; the batch keeps running and
              this bar picks up where it is when you come back.
            </span>
          </div>
          <div
            className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-white/70"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={job.total}
            aria-valuenow={finished}
            aria-label="Batch progress"
          >
            <div className="h-full rounded-full bg-navy transition-all duration-500" style={{ width: `${pct}%` }} />
          </div>
        </div>
      )}
      {stopped && !busy && (
        <div className="mb-4 rounded-md border border-warn/40 bg-warn-light px-3 py-2 text-sm text-warn" role="alert">
          <div className="flex items-start justify-between gap-3">
            <div>
              <strong>Batch stopped early: Gemini quota reached.</strong> {stopped.done} complaint
              {stopped.done === 1 ? "" : "s"} triaged; {stopped.total - stopped.done} left in the incoming queue
              {" "}(they are picked up by the next batch, nothing was lost).{" "}
              {stopped.stopped_daily
                ? "The daily quota resets at midnight Pacific time."
                : "Wait a minute and try again; if it stops again right away, the daily quota is used up."}
              <span className="mt-1 block text-xs opacity-80">{stopped.stopped_reason}</span>
            </div>
            <button onClick={() => setStopped(null)} className="text-xs underline" aria-label="Dismiss">
              Dismiss
            </button>
          </div>
        </div>
      )}
      {batchError && !busy && (
        <div className="mb-4">
          <ErrorBox error={batchError} />
        </div>
      )}
      {lastRun && !busy && (
        <div className="mb-4 rounded-md border border-ok/30 bg-ok-light px-3 py-2 text-sm text-ok" role="status">
          {lastRun.triaged === 0 && lastRun.errors === 0
            ? "No incoming complaints are waiting to be triaged."
            : `Done: ${lastRun.triaged} complaint${lastRun.triaged === 1 ? "" : "s"} triaged${lastRun.errors ? `, ${lastRun.errors} failed (see error above)` : ""}.`}
        </div>
      )}
      {mock && (
        <div className="mb-4 rounded-md border border-warn/40 bg-warn-light px-3 py-2 text-sm text-warn">
          Mock mode: no Gemini or OpenAI key is set, so rule-based logic stands in for the LLM.
        </div>
      )}
      <Card
        right={
          <div className="flex items-center gap-3 text-sm">
            <span className="text-muted">{total} {view === "open" ? "open" : "closed"}</span>
            <select value={status} onChange={(e) => setStatus(e.target.value)} className="rounded border border-line px-2 py-1">
              {STATUSES[view].map((s) => (
                <option key={s} value={s}>
                  {s ? s.replace("_", " ") : "All statuses"}
                </option>
              ))}
            </select>
            <select value={risk} onChange={(e) => setRisk(e.target.value)} className="rounded border border-line px-2 py-1">
              {RISKS.map((r) => (
                <option key={r} value={r}>
                  {r ? `${r} risk` : "All risk levels"}
                </option>
              ))}
            </select>
          </div>
        }
      >
        <Tabs
          label="Case views"
          value={view}
          onChange={setView}
          tabs={[
            { id: "open", label: "Open", count: counts?.open },
            { id: "closed", label: "Closed", count: counts?.closed },
          ]}
        />
        {error ? (
          <ErrorBox error={error} />
        ) : rows ? (
          <QueueTable
            rows={rows}
            closed={view === "closed"}
            empty={view === "closed" ? "No closed cases yet. Approved and closed cases appear here." : undefined}
          />
        ) : (
          <Loading />
        )}
      </Card>
    </>
  );
}
