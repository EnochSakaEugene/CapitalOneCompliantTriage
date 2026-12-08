"use client";
import { QueueTable } from "@/components/queue-table";
import { Card, ErrorBox, Loading, PageHeader, RefreshControl, Tabs, useTabParam } from "@/components/ui";
import { api } from "@/lib/api";
import { useLive } from "@/lib/useLive";

const VIEWS = ["open", "closed"] as const;
type View = (typeof VIEWS)[number];

export default function EscalationsPage() {
  const [view, setView] = useTabParam<View>(VIEWS, "open");
  // Open: escalated cases waiting for Compliance. Closed: cases Compliance has closed.
  const { data, error, updatedAt, loading, refresh } = useLive(async () => {
    const [open, closed] = await Promise.all([
      api.complaints({ status: "escalated", limit: view === "open" ? "200" : "1" }),
      api.complaints({ view: "closed", status: "closed", limit: view === "closed" ? "200" : "1" }),
    ]);
    return { list: view === "open" ? open : closed, counts: { open: open.total, closed: closed.total } };
  }, [view]);
  const rows = data?.list.items ?? null;

  return (
    <>
      <PageHeader
        title="Escalations"
        subtitle="High-risk complaints routed to Compliance: fraud, identity theft, discrimination, servicemember and legal threats."
        actions={<RefreshControl updatedAt={updatedAt} loading={loading} onRefresh={refresh} />}
      />
      <Card right={data ? <span className="text-sm text-muted">{data.list.total} {view === "open" ? "escalated" : "closed"}</span> : undefined}>
        <Tabs
          label="Escalation views"
          value={view}
          onChange={setView}
          tabs={[
            { id: "open", label: "Open escalations", count: data?.counts.open },
            { id: "closed", label: "Closed", count: data?.counts.closed },
          ]}
        />
        {error && !rows ? (
          <ErrorBox error={error} />
        ) : rows ? (
          <QueueTable
            rows={rows}
            closed={view === "closed"}
            empty={view === "closed" ? "No closed escalations yet." : "No open escalations."}
          />
        ) : (
          <Loading />
        )}
      </Card>
    </>
  );
}
