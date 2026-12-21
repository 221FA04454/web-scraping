import { useCallback, useEffect, useState } from "react";
import {
  fetchClassificationStatistics,
  type ClassificationStatistics,
} from "../api/classification";
import { listCollectionJobs } from "../api/collections";
import {
  fetchIngestionStatistics,
  type IngestionStatistics,
  type JobItem,
} from "../api/ingestion";
import { listPublishedArtifacts } from "../api/publishing";
import type { NavSection } from "../components/Layout";

interface OverviewPageProps {
  onNavigate: (section: NavSection) => void;
}

function friendlyJobStatus(job: JobItem): { label: string; cls: string } {
  if (job.outcome === "blocked_robots") return { label: "Restricted", cls: "status-degraded" };
  if (job.outcome === "partial_success") return { label: "Partially Completed", cls: "status-degraded" };
  if (job.status === "completed") return { label: "Completed", cls: "status-ok" };
  if (job.status === "failed") return { label: "Failed", cls: "status-unhealthy" };
  if (job.status === "running") return { label: "Processing", cls: "status-info" };
  return { label: "Pending", cls: "status-pending" };
}

export function OverviewPage({ onNavigate }: OverviewPageProps) {
  const [ingStats, setIngStats] = useState<IngestionStatistics | null>(null);
  const [clsStats, setClsStats] = useState<ClassificationStatistics | null>(null);
  const [pdfCount, setPdfCount] = useState<number>(0);
  const [recentJobs, setRecentJobs] = useState<JobItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [ing, cls, arts, jobs] = await Promise.all([
        fetchIngestionStatistics(),
        fetchClassificationStatistics(),
        listPublishedArtifacts({}),
        listCollectionJobs(),
      ]);
      setIngStats(ing);
      setClsStats(cls);
      setPdfCount(arts.length);
      setRecentJobs(jobs.slice(0, 6));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load overview metrics");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="stack">
      <div className="hero-card">
        <div>
          <h2>Welcome to SAP Documentation Hub</h2>
          <p>
            Collect permitted SAP documentation by product, module, and topic, review
            automated classifications, and download verified PDFs or complete ZIP bundles.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => onNavigate("find")}
        >
          Find SAP Documentation
        </button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="kpi-grid">
        <div className="kpi-card">
          <span className="kpi-label">Total Collected Documents</span>
          <strong className="kpi-value">{ingStats?.total_documents ?? "-"}</strong>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Successfully Processed</span>
          <strong className="kpi-value">{ingStats?.processed_documents ?? "-"}</strong>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Awaiting Review</span>
          <strong className="kpi-value">{clsStats?.awaiting_manual_review ?? "-"}</strong>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Failed Collections</span>
          <strong className="kpi-value">{ingStats?.failed_jobs ?? "-"}</strong>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">Available PDF Collections</span>
          <strong className="kpi-value">{pdfCount}</strong>
        </div>
      </div>

      <section className="card">
        <div className="card-header">
          <div>
            <h2>Quick Shortcuts</h2>
            <p className="muted">Jump directly to common documentation workflows</p>
          </div>
          <button type="button" className="btn btn-secondary" onClick={() => void load()}>
            Refresh
          </button>
        </div>
        <div className="actions-cell">
          <button type="button" className="btn btn-primary" onClick={() => onNavigate("find")}>
            Start a New Collection
          </button>
          <button type="button" className="btn btn-secondary" onClick={() => onNavigate("documents")}>
            Browse Documents
          </button>
          <button type="button" className="btn btn-secondary" onClick={() => onNavigate("downloads")}>
            View Recent Downloads
          </button>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <div>
            <h2>Recent Collection Activity</h2>
            <p className="muted">Latest topic collection and upload requests</p>
          </div>
          <button type="button" className="btn btn-secondary" onClick={() => onNavigate("activity")}>
            View All Activity
          </button>
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Request Date</th>
                <th>Status</th>
                <th>Summary</th>
              </tr>
            </thead>
            <tbody>
              {recentJobs.map((job) => {
                const st = friendlyJobStatus(job);
                return (
                  <tr key={job.id}>
                    <td>{new Date(job.created_at).toLocaleString()}</td>
                    <td>
                      <span className={`status-pill ${st.cls}`}>{st.label}</span>
                    </td>
                    <td className="truncate-cell">
                      {job.error_message || (job.status === "completed" ? "Collection completed" : "In queue")}
                    </td>
                  </tr>
                );
              })}
              {recentJobs.length === 0 && (
                <tr>
                  <td colSpan={3} className="muted">
                    No collection requests recorded yet. Click "Find SAP Documentation" to begin.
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

