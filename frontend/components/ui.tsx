"use client";
// Small shared UI pieces: badges, cards, page header, loading/error states.
import { useEffect, useState, type ReactNode } from "react";
import type { Risk } from "@/lib/api";

export function RiskBadge({ level }: { level: Risk | null }) {
  if (!level) return <span className="text-xs text-muted">Not triaged</span>;
  const styles: Record<Risk, string> = {
    high: "bg-alert-light text-alert ring-alert/30",
    medium: "bg-warn-light text-warn ring-warn/30",
    low: "bg-ok-light text-ok ring-ok/30",
  };
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold ring-1 ${styles[level]}`}>
      {level === "high" ? "High risk" : level === "medium" ? "Medium" : "Low"}
    </span>
  );
}

export function DeadlineChip({ daysLeft }: { daysLeft: number | null }) {
  if (daysLeft === null) return <span className="text-xs text-muted">—</span>;
  const cls =
    daysLeft < 0 ? "text-alert font-semibold" : daysLeft <= 3 ? "text-warn font-semibold" : "text-ink";
  const label = daysLeft < 0 ? `${-daysLeft}d overdue` : `${daysLeft}d left`;
  return <span className={`text-sm tabular-nums ${cls}`}>{label}</span>;
}

export function StatusPill({ status }: { status: string }) {
  const map: Record<string, string> = {
    new: "bg-gray-100 text-gray-700",
    awaiting_review: "bg-navy-light text-navy",
    escalated: "bg-alert-light text-alert",
    approved: "bg-ok-light text-ok",
    closed: "bg-gray-200 text-gray-700",
  };
  return (
    <span className={`rounded px-2 py-0.5 text-xs font-medium ${map[status] ?? "bg-gray-100"}`}>
      {status.replace("_", " ")}
    </span>
  );
}

export function FlagChips({ flags }: { flags: string[] }) {
  return (
    <div className="flex flex-wrap gap-1">
      {flags.map((f) => (
        <span key={f} className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-700">
          {f.replaceAll("_", " ")}
        </span>
      ))}
    </div>
  );
}

export function Card({ title, children, right }: { title?: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="rounded-lg border border-line bg-white p-4 shadow-sm">
      {(title || right) && (
        <div className="mb-3 flex items-center justify-between">
          {title && <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">{title}</h2>}
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-2xl font-semibold text-navy-dark">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-muted">{subtitle}</p>}
      </div>
      {actions}
    </div>
  );
}

export function Button({
  children,
  onClick,
  variant = "primary",
  disabled,
  busy = false,
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "secondary" | "danger";
  disabled?: boolean;
  /** Shows a spinner and a slow blink until the work finishes. */
  busy?: boolean;
}) {
  const styles = {
    primary: "bg-navy text-white hover:bg-navy-dark",
    secondary: "border border-line bg-white text-ink hover:bg-gray-50",
    danger: "border border-alert text-alert bg-white hover:bg-alert-light",
  }[variant];
  return (
    <button
      onClick={onClick}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`inline-flex items-center gap-2 rounded-md px-3.5 py-2 text-sm font-medium transition disabled:cursor-not-allowed ${
        busy ? "tiq-busy cursor-wait" : "disabled:opacity-50"} ${styles}`}
    >
      {busy && (
        <svg viewBox="0 0 24 24" className="h-4 w-4 animate-spin" aria-hidden="true">
          <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="3" fill="none" opacity="0.25" />
          <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" fill="none" strokeLinecap="round" />
        </svg>
      )}
      {children}
    </button>
  );
}

/** Turns a raw error into a plain-language headline; the raw text stays underneath for debugging. */
export function explainError(error: string): string {
  const e = error.toLowerCase();
  if (e.includes("failed to fetch") || e.includes("networkerror") || e.includes("load failed"))
    return "Could not reach the TriageIQ back end. Is it running? (docker compose up -d)";
  if (e.includes("errno -2") || e.includes("name or service not known") || e.includes("getaddrinfo") ||
      e.includes("connecterror") || e.includes("connection refused") || e.includes("timed out") || e.includes("errno -3"))
    return "The back end is running but could not reach the AI provider (Gemini). Check your internet or VPN, restart Docker Desktop if it persists, then try again.";
  if (e.includes("429") || e.includes("resource_exhausted") || e.includes("quota"))
    return "Gemini rate limit or daily quota reached. Wait a minute (or until the daily reset) and try again.";
  if (e.startsWith("401")) return "Your session has expired. Please log in again.";
  if (e.startsWith("403")) return "Your role is not allowed to do this.";
  if (e.startsWith("404")) return "Not found. It may have been removed.";
  return "Something went wrong. Try again; if it keeps happening, check the back-end logs (docker compose logs backend).";
}

export function ErrorBox({ error }: { error: string }) {
  return (
    <div className="rounded-md border border-alert/40 bg-alert-light p-3 text-sm text-alert" role="alert">
      {explainError(error)} <span className="block text-xs opacity-80">{error}</span>
    </div>
  );
}

export function Loading() {
  return <p className="text-sm text-muted">Loading…</p>;
}

export function RefreshControl({
  updatedAt,
  loading,
  onRefresh,
}: {
  updatedAt: Date | null;
  loading: boolean;
  onRefresh: () => void;
}) {
  return (
    <div className="flex items-center gap-3 text-xs text-muted print:hidden">
      <span>
        {loading ? "Updating…" : updatedAt ? `Updated ${updatedAt.toLocaleTimeString()} · auto-refreshes` : ""}
      </span>
      <Button variant="secondary" onClick={onRefresh} disabled={loading}>
        Refresh
      </Button>
    </div>
  );
}

/** Tabs for switching a list between views, e.g. Open and Closed cases. */
export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { id: T; label: string; count?: number | null }[];
  value: T;
  onChange: (id: T) => void;
  label: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="mb-3 flex gap-1 border-b border-line print:hidden">
      {tabs.map((t) => {
        const active = t.id === value;
        return (
          <button
            key={t.id}
            role="tab"
            aria-selected={active}
            onClick={() => onChange(t.id)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium ${
              active ? "border-navy text-navy" : "border-transparent text-muted hover:text-navy-dark"
            }`}
          >
            {t.label}
            {t.count != null && (
              <span className={`ml-2 rounded-full px-2 py-0.5 text-xs ${active ? "bg-navy-light text-navy" : "bg-gray-100 text-muted"}`}>
                {t.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

/** Keeps a tab choice in the address bar (?tab=closed) so Back from a case returns to the same tab. */
export function useTabParam<T extends string>(allowed: readonly T[], fallback: T): [T, (t: T) => void] {
  const [tab, setTab] = useState<T>(fallback);
  useEffect(() => {
    const v = new URLSearchParams(window.location.search).get("tab") as T | null;
    if (v && allowed.includes(v)) setTab(v);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const change = (t: T) => {
    setTab(t);
    const url = new URL(window.location.href);
    if (t === fallback) url.searchParams.delete("tab");
    else url.searchParams.set("tab", t);
    window.history.replaceState(null, "", url.toString());
  };
  return [tab, change];
}
