"use client";
import { useEffect, useState } from "react";
import { QueueTable } from "@/components/queue-table";
import { Button, Card, ErrorBox, Loading, PageHeader, RefreshControl } from "@/components/ui";
import { api } from "@/lib/api";
import { useLive } from "@/lib/useLive";
import { can } from "@/lib/access";
import { useAuth } from "@/lib/auth";

const STATUSES = ["", "new", "awaiting_review", "escalated", "approved", "closed"];
const RISKS = ["", "high", "medium", "low"];

export default function QueuePage() {
  const { user } = useAuth();
  const [status, setStatus] = useState("");
  const [risk, setRisk] = useState("");
  const [busy, setBusy] = useState(false);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [mock, setMock] = useState<boolean | null>(null);
  const [lastRun, setLastRun] = useState<{ triaged: number; errors: number } | null>(null);
  const live = useLive(() => api.complaints({ status, risk, limit: "100" }), [status, risk]);
  const rows = live.data?.items ?? null;
  const total = live.data?.total ?? 0;
  const error = batchError ?? (rows ? null : live.error);
  const load = live.refresh;
  useEffect(() => {
    if (!lastRun) return;
    const id = window.setTimeout(() => setLastRun(null), 10000);
    return () => window.clearTimeout(id);
  }, [lastRun]);
  useEffect(() => {
    api.health().then((h) => setMock(h.mock_llm)).catch(() => {});
  }, []);

  const runBatch = async () => {
    setBusy(true);
    try {
      setBatchError(null);
      setLastRun(null);
      const r = await api.triageBatch(10);
      setLastRun({ triaged: r.triaged.length, errors: r.errors.length });
      if (r.errors.length) setBatchError(`${r.errors.length} complaint(s) failed: ${r.errors[0].error}`);
      await load();
    } catch (e) {
      setBatchError(String(e));
    } finally {
      setBusy(false);
    }
  };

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
                {busy ? "Agents triaging 10 complaints…" : "Triage next 10 incoming"}
              </Button>
            )}
          </div>
        }
      />
      {busy && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-navy/30 bg-navy-light px-3 py-2 text-sm text-navy-dark" role="status">
          <span className="tiq-blink h-2.5 w-2.5 rounded-full bg-navy" aria-hidden="true" />
          Agents are working through the next 10 complaints. This usually takes 1–3 minutes; the queue updates when they finish.
        </div>
      )}
      {lastRun && !busy && (
        <div className="mb-4 rounded-md border border-ok/30 bg-ok-light px-3 py-2 text-sm text-ok" role="status">
          Done: {lastRun.triaged} complaint{lastRun.triaged === 1 ? "" : "s"} triaged{lastRun.errors ? `, ${lastRun.errors} failed (see error above)` : ""}.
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
            <span className="text-muted">{total} complaints</span>
            <select value={status} onChange={(e) => setStatus(e.target.value)} className="rounded border border-line px-2 py-1">
              {STATUSES.map((s) => (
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
        {error ? <ErrorBox error={error} /> : rows ? <QueueTable rows={rows} /> : <Loading />}
      </Card>
    </>
  );
}
