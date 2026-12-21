import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  SAP_PRODUCT_CATEGORIES,
  cancelJob,
  createSource,
  deleteSource,
  fetchIngestionStatistics,
  getDocumentDownloadUrl,
  listDocuments,
  listIngestionJobs,
  listSources,
  retryJob,
  startDiscovery,
  startIngestion,
  toggleSourceActive,
  type DocumentItem,
  type IngestionStatistics,
  type JobItem,
  type SourceItem,
} from "../api/ingestion";

export function IngestionSection() {
  const [stats, setStats] = useState<IngestionStatistics | null>(null);
  const [sources, setSources] = useState<SourceItem[]>([]);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<boolean>(false);

  // Add Source Form
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("https://help.sap.com/docs/");
  const [category, setCategory] = useState("s4hana");
  const [maxDepth, setMaxDepth] = useState(2);
  const [maxPages, setMaxPages] = useState(50);

  // Document filters
  const [filterCategory, setFilterCategory] = useState("");
  const [filterType, setFilterType] = useState("");
  const [searchQuery, setSearchQuery] = useState("");

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [s, srcList, jobList, docList] = await Promise.all([
        fetchIngestionStatistics(),
        listSources(),
        listIngestionJobs(),
        listDocuments({
          sap_product_category: filterCategory || undefined,
          document_type: filterType || undefined,
          search: searchQuery || undefined,
        }),
      ]);
      setStats(s);
      setSources(srcList);
      setJobs(jobList);
      setDocuments(docList);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load ingestion data");
    }
  }, [filterCategory, filterType, searchQuery]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleAddSource(e: FormEvent) {
    e.preventDefault();
    if (!name.trim() || !baseUrl.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await createSource({
        name: name.trim(),
        sap_product_category: category,
        base_url: baseUrl.trim(),
        max_depth: maxDepth,
        max_pages: maxPages,
      });
      setName("");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create source");
    } finally {
      setBusy(false);
    }
  }

  async function runAction(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dashboard-stack">
      {/* Statistics */}
      <section className="card">
        <div className="card-header">
          <div>
            <h2>Documentation Ingestion Overview</h2>
            <p className="muted">Phase 2 discovery, download, extraction, and queue metrics</p>
          </div>
          <button className="btn" onClick={() => void loadAll()} disabled={busy}>
            Refresh Data
          </button>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        {stats && (
          <div className="stats-grid">
            <div className="stat-box">
              <span className="stat-label">Sources (Active / Total)</span>
              <strong className="stat-value">
                {stats.active_sources} / {stats.total_sources}
              </strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Discovered URLs</span>
              <strong className="stat-value">{stats.total_discovered_urls}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Documents (Processed / Total)</span>
              <strong className="stat-value">
                {stats.processed_documents} / {stats.total_documents}
              </strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Failed / Duplicates</span>
              <strong className="stat-value">
                {stats.failed_documents} / {stats.duplicate_events}
              </strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Active Jobs (Queued / Running)</span>
              <strong className="stat-value">
                {stats.queued_jobs} / {stats.running_jobs}
              </strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Stored Bytes</span>
              <strong className="stat-value">
                {(stats.total_storage_bytes / 1024).toFixed(1)} KB
              </strong>
            </div>
          </div>
        )}
      </section>

      {/* Source Management */}
      <section className="card">
        <h2>Source Management</h2>
        <p className="muted" style={{ marginBottom: "1rem" }}>
          Register SAP documentation sources and trigger discovery or ingestion
        </p>

        <form className="inline-form" onSubmit={(e) => void handleAddSource(e)}>
          <input
            type="text"
            placeholder="Source Name (e.g. SAP S/4HANA Docs)"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
          <select value={category} onChange={(e) => setCategory(e.target.value)}>
            {SAP_PRODUCT_CATEGORIES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
          <input
            type="url"
            placeholder="https://help.sap.com/docs/"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            required
          />
          <input
            type="number"
            min={0}
            max={6}
            value={maxDepth}
            onChange={(e) => setMaxDepth(Number(e.target.value))}
            title="Max Crawl Depth"
            style={{ width: "80px" }}
          />
          <input
            type="number"
            min={1}
            max={2000}
            value={maxPages}
            onChange={(e) => setMaxPages(Number(e.target.value))}
            title="Max Pages"
            style={{ width: "90px" }}
          />
          <button className="btn" type="submit" disabled={busy}>
            Add Source
          </button>
        </form>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Category</th>
                <th>URL</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {sources.map((src) => (
                <tr key={src.id}>
                  <td>{src.name}</td>
                  <td>{src.sap_product_category}</td>
                  <td className="truncate-cell">{src.base_url}</td>
                  <td>{src.is_active ? "Active" : "Disabled"}</td>
                  <td className="actions-cell">
                    <button
                      className="btn-sm"
                      disabled={busy || !src.is_active}
                      onClick={() => void runAction(() => startDiscovery(src.id, false))}
                    >
                      Discover
                    </button>
                    <button
                      className="btn-sm"
                      disabled={busy || !src.is_active}
                      onClick={() => void runAction(() => startIngestion(src.id))}
                    >
                      Ingest
                    </button>
                    <button
                      className="btn-sm"
                      disabled={busy}
                      onClick={() => void runAction(() => toggleSourceActive(src.id, !src.is_active))}
                    >
                      {src.is_active ? "Disable" : "Enable"}
                    </button>
                    <button
                      className="btn-sm btn-danger"
                      disabled={busy}
                      onClick={() => void runAction(() => deleteSource(src.id))}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
              {sources.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No sources registered yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Ingestion Jobs */}
      <section className="card">
        <h2>Recent Ingestion &amp; Discovery Jobs</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Type</th>
                <th>Status</th>
                <th>Stage</th>
                <th>Outcome / Error</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.id}>
                  <td>{job.job_type}</td>
                  <td>{job.status}</td>
                  <td>{job.current_stage}</td>
                  <td className="truncate-cell">{job.error_message || job.outcome || "-"}</td>
                  <td className="actions-cell">
                    {(job.status === "failed" || job.status === "cancelled") && (
                      <button
                        className="btn-sm"
                        disabled={busy}
                        onClick={() => void runAction(() => retryJob(job.id))}
                      >
                        Retry
                      </button>
                    )}
                    {(job.status === "queued" || job.status === "running") && (
                      <button
                        className="btn-sm btn-danger"
                        disabled={busy}
                        onClick={() => void runAction(() => cancelJob(job.id))}
                      >
                        Cancel
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No jobs recorded yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Document Browser */}
      <section className="card">
        <h2>Ingested Documents</h2>
        <div className="inline-form" style={{ marginBottom: "1rem" }}>
          <input
            type="text"
            placeholder="Search by title or URL..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <select value={filterCategory} onChange={(e) => setFilterCategory(e.target.value)}>
            <option value="">All Products</option>
            {SAP_PRODUCT_CATEGORIES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
          <select value={filterType} onChange={(e) => setFilterType(e.target.value)}>
            <option value="">All Types</option>
            <option value="html">HTML</option>
            <option value="pdf">PDF</option>
            <option value="xml">XML</option>
            <option value="text">Text</option>
          </select>
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Title</th>
                <th>Product</th>
                <th>Type</th>
                <th>Extraction</th>
                <th>Original</th>
              </tr>
            </thead>
            <tbody>
              {documents.map((doc) => (
                <tr key={doc.id}>
                  <td className="truncate-cell">{doc.title}</td>
                  <td>{doc.sap_product_category || "-"}</td>
                  <td>{doc.document_type}</td>
                  <td>{doc.extraction_status}</td>
                  <td>
                    <a
                      href={getDocumentDownloadUrl(doc.id)}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-sm"
                    >
                      Download
                    </a>
                  </td>
                </tr>
              ))}
              {documents.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No documents ingested yet.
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

