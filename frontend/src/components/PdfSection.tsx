import { useCallback, useEffect, useState, type FormEvent } from "react";
import { listDocuments, type DocumentItem, type JobItem } from "../api/ingestion";
import {
  cancelPdfJob,
  fetchPdfStatistics,
  generatePdf,
  getGeneratedPdfDownloadUrl,
  listDocumentVersionOptions,
  listGeneratedPdfs,
  listPdfJobs,
  listPdfTemplates,
  retryPdfJob,
  type DocumentVersionOption,
  type GeneratedPdfItem,
  type PdfStatistics,
  type PdfTemplateItem,
} from "../api/pdf";

export function PdfSection() {
  const [stats, setStats] = useState<PdfStatistics | null>(null);
  const [templates, setTemplates] = useState<PdfTemplateItem[]>([]);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [versions, setVersions] = useState<DocumentVersionOption[]>([]);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [pdfs, setPdfs] = useState<GeneratedPdfItem[]>([]);

  const [selectedDocId, setSelectedDocId] = useState("");
  const [selectedVerId, setSelectedVerId] = useState("");
  const [selectedTemplateId, setSelectedTemplateId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [s, tpls, docs, jobList, pdfList] = await Promise.all([
        fetchPdfStatistics(),
        listPdfTemplates(),
        listDocuments({}),
        listPdfJobs(),
        listGeneratedPdfs(),
      ]);
      setStats(s);
      setTemplates(tpls);
      setDocuments(docs);
      setJobs(jobList);
      setPdfs(pdfList);

      if (!selectedTemplateId && tpls.length > 0) {
        setSelectedTemplateId(tpls[0].id);
      }
      if (!selectedDocId && docs.length > 0) {
        setSelectedDocId(docs[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load PDF generation data");
    }
  }, [selectedDocId, selectedTemplateId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!selectedDocId) {
      setVersions([]);
      setSelectedVerId("");
      return;
    }
    void listDocumentVersionOptions(selectedDocId)
      .then((vers) => {
        setVersions(vers);
        setSelectedVerId(vers[0]?.id ?? "");
      })
      .catch(() => setVersions([]));
  }, [selectedDocId]);

  async function handleGenerate(e: FormEvent) {
    e.preventDefault();
    if (!selectedDocId) return;
    setBusy(true);
    setError(null);
    try {
      await generatePdf({
        document_id: selectedDocId,
        document_version_id: selectedVerId || undefined,
        template_id: selectedTemplateId || undefined,
      });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start PDF generation");
    } finally {
      setBusy(false);
    }
  }

  async function runJobAction(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "PDF job action failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dashboard-stack">
      <section className="card">
        <div className="card-header">
          <div>
            <h2>PDF Generation &amp; Publishing</h2>
            <p className="muted">
              Phase 3 formatted A4 PDF rendering, templates, versioning, and downloads
            </p>
          </div>
          <button className="btn" onClick={() => void loadAll()} disabled={busy}>
            Refresh PDFs
          </button>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        {stats && (
          <div className="stats-grid" style={{ marginBottom: "1rem" }}>
            <div className="stat-box">
              <span className="stat-label">Generated PDFs (Total)</span>
              <strong className="stat-value">{stats.total_generated_pdfs}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Generated Today</span>
              <strong className="stat-value">{stats.pdfs_generated_today}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Active PDF Jobs</span>
              <strong className="stat-value">{stats.active_jobs}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Failed PDF Jobs</span>
              <strong className="stat-value">{stats.failed_jobs}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Total PDF Storage</span>
              <strong className="stat-value">
                {(stats.total_pdf_bytes / 1024).toFixed(1)} KB
              </strong>
            </div>
          </div>
        )}

        <form className="inline-form" onSubmit={(e) => void handleGenerate(e)}>
          <select
            value={selectedDocId}
            onChange={(e) => setSelectedDocId(e.target.value)}
            required
          >
            <option value="">Select Source Document...</option>
            {documents.map((doc) => (
              <option key={doc.id} value={doc.id}>
                {doc.title} ({doc.document_type})
              </option>
            ))}
          </select>

          <select
            value={selectedVerId}
            onChange={(e) => setSelectedVerId(e.target.value)}
          >
            {versions.length === 0 && <option value="">Latest Version</option>}
            {versions.map((v) => (
              <option key={v.id} value={v.id}>
                Doc v{v.version_number}
              </option>
            ))}
          </select>

          <select
            value={selectedTemplateId}
            onChange={(e) => setSelectedTemplateId(e.target.value)}
          >
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name} (v{t.version})
              </option>
            ))}
          </select>

          <button className="btn" type="submit" disabled={busy || !selectedDocId}>
            Generate PDF
          </button>
        </form>
      </section>

      <section className="card">
        <h2>PDF Generation Jobs</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Stage</th>
                <th>Outcome / Error</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.id}>
                  <td>{job.status}</td>
                  <td>{job.current_stage}</td>
                  <td className="truncate-cell">{job.error_message || job.outcome || "-"}</td>
                  <td className="actions-cell">
                    {(job.status === "failed" || job.status === "cancelled") && (
                      <button
                        className="btn-sm"
                        disabled={busy}
                        onClick={() => void runJobAction(() => retryPdfJob(job.id))}
                      >
                        Retry
                      </button>
                    )}
                    {(job.status === "queued" || job.status === "running") && (
                      <button
                        className="btn-sm btn-danger"
                        disabled={busy}
                        onClick={() => void runJobAction(() => cancelPdfJob(job.id))}
                      >
                        Cancel
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={4} className="muted">
                    No PDF generation jobs yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>Generated PDFs &amp; Versions</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Title</th>
                <th>Product</th>
                <th>PDF Version</th>
                <th>Size</th>
                <th>Download</th>
              </tr>
            </thead>
            <tbody>
              {pdfs.map((pdf) => (
                <tr key={pdf.id}>
                  <td className="truncate-cell">{pdf.title}</td>
                  <td>{pdf.sap_product_category || "-"}</td>
                  <td>
                    v{pdf.generation_number} {pdf.is_latest ? "(Latest)" : ""}
                  </td>
                  <td>{(pdf.byte_size / 1024).toFixed(1)} KB</td>
                  <td>
                    <a
                      href={getGeneratedPdfDownloadUrl(pdf.id)}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-sm"
                    >
                      Download PDF
                    </a>
                  </td>
                </tr>
              ))}
              {pdfs.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No PDFs generated yet.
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

