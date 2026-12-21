import { useCallback, useEffect, useState } from "react";
import { cancelJob, listIngestionJobs, retryJob, type JobItem } from "../api/ingestion";

const STAGE_LABELS: Record<string, string> = {
  pending: "1. Request received",
  fetching: "2. Checking sources & retrieving documents",
  preserving: "3. Saving original files",
  extracting: "4. Extracting document content",
  classifying: "5. Organizing & classifying topics",
  generating_pdf: "6. Preparing PDF documents",
  finalizing: "7. Finalizing results",
};

const TYPE_LABELS: Record<string, string> = {
  discover_source: "Source Discovery",
  collect_topic: "Topic Collection",
  ingest_url: "Document Retrieval",
  analyze_document: "Document Organization",
  publish_topic_pdf: "Topic PDF Publishing",
  create_zip_archive: "ZIP Archive Packaging",
  generate_pdf: "Single PDF Generation",
};

function friendlyStatus(job: JobItem): { label: string; cls: string } {
  if (job.outcome === "blocked_robots") return { label: "Restricted", cls: "status-degraded" };
  if (job.outcome === "partial_success") return { label: "Partially Completed", cls: "status-degraded" };
  if (job.status === "completed") return { label: "Completed", cls: "status-ok" };
  if (job.status === "failed") return { label: "Failed", cls: "status-unhealthy" };
  if (job.status === "running") return { label: "Processing", cls: "status-info" };
  if (job.status === "cancelled") return { label: "Cancelled", cls: "status-degraded" };
  return { label: "Pending", cls: "status-pending" };
}

function friendlyMessage(job: JobItem, showTech: boolean): string {
  if (showTech && job.error_message) return job.error_message;
  if (job.outcome === "blocked_robots") {
    return "Access is restricted by the external website's robots.txt policy.";
  }
  if (job.outcome === "partial_success") {
    return "Completed with some unavailable or skipped items.";
  }
  if (job.outcome === "skipped_duplicate") {
    return "Document already exists with identical content.";
  }
  if (job.status === "failed") {
    return "This request could not be completed. Enable Technical Diagnostics for details.";
  }
  if (job.status === "completed") {
    return "Completed successfully.";
  }
  return "In progress.";
}

export function CollectionActivityPage() {
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [showTechnical, setShowTechnical] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const list = await listIngestionJobs();
      setJobs(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load activity");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function runAction(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h2 className="page-title">Collection Activity</h2>
          <p className="page-subtitle">
            Track collection, organization, PDF preparation, and ZIP packaging requests
          </p>
        </div>
        <div className="actions-cell">
          <label className="check-pill">
            <input
              type="checkbox"
              checked={showTechnical}
              onChange={(e) => setShowTechnical(e.target.checked)}
            />
            <span>Technical Diagnostics</span>
          </label>
          <button type="button" className="btn btn-secondary" onClick={() => void load()} disabled={busy}>
            Refresh
          </button>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <section className="card">
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Activity</th>
                <th>Current Step</th>
                <th>Status</th>
                <th>Summary</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => {
                const st = friendlyStatus(job);
                return (
                  <tr key={job.id}>
                    <td>
                      <strong>{TYPE_LABELS[job.job_type] || job.job_type}</strong>
                      <div className="muted" style={{ fontSize: "0.75rem" }}>
                        {new Date(job.created_at).toLocaleString()}
                      </div>
                    </td>
                    <td>{STAGE_LABELS[job.current_stage] || job.current_stage}</td>
                    <td>
                      <span className={`status-pill ${st.cls}`}>{st.label}</span>
                    </td>
                    <td className="truncate-cell">{friendlyMessage(job, showTechnical)}</td>
                    <td className="actions-cell">
                      {(job.status === "failed" || job.status === "cancelled") && (
                        <button
                          type="button"
                          className="btn-sm"
                          disabled={busy}
                          onClick={() => void runAction(() => retryJob(job.id))}
                        >
                          Retry
                        </button>
                      )}
                      {(job.status === "queued" || job.status === "running") && (
                        <button
                          type="button"
                          className="btn-sm btn-danger"
                          disabled={busy}
                          onClick={() => void runAction(() => cancelJob(job.id))}
                        >
                          Cancel
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No collection activity recorded yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

