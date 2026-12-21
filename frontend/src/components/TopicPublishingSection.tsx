import { useCallback, useEffect, useState } from "react";
import {
  listProductReleases,
  listSapProducts,
  listSapTopics,
  listTopicSubtopics,
  type SapProduct,
  type SapRelease,
  type SapTopic,
} from "../api/catalogue";
import type { JobItem } from "../api/ingestion";
import { listPdfTemplates, type PdfTemplateItem } from "../api/pdf";
import {
  createZipArchive,
  getPublishedArtifactDownloadUrl,
  getZipArchiveDownloadUrl,
  listPublishedArtifacts,
  listPublishingJobs,
  listZipArchives,
  previewEligibleDocuments,
  startTopicPdfPublishing,
  type PublishedArchive,
  type TopicEligibilityPreview,
  type TopicPdfArtifact,
} from "../api/publishing";

interface PublishingResultItem {
  topic_code?: string;
  topic_name?: string;
  status: string;
  artifact_id?: string | null;
  file_name?: string;
  message?: string;
}

export function TopicPublishingSection() {
  const [products, setProducts] = useState<SapProduct[]>([]);
  const [releases, setReleases] = useState<SapRelease[]>([]);
  const [modules, setModules] = useState<SapTopic[]>([]);
  const [subtopics, setSubtopics] = useState<SapTopic[]>([]);
  const [templates, setTemplates] = useState<PdfTemplateItem[]>([]);

  const [productId, setProductId] = useState("");
  const [releaseId, setReleaseId] = useState("");
  const [moduleId, setModuleId] = useState("");
  const [selectedSubtopicIds, setSelectedSubtopicIds] = useState<string[]>([]);
  const [outputMode, setOutputMode] = useState<"subtopic" | "master" | "bulk">("subtopic");
  const [includeMaster, setIncludeMaster] = useState(false);
  const [templateId, setTemplateId] = useState("");

  const [previews, setPreviews] = useState<TopicEligibilityPreview[]>([]);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [artifacts, setArtifacts] = useState<TopicPdfArtifact[]>([]);
  const [archives, setArchives] = useState<PublishedArchive[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refreshOutputs = useCallback(async () => {
    try {
      const [jobList, artList, archList] = await Promise.all([
        listPublishingJobs(),
        listPublishedArtifacts({
          productId: productId || undefined,
          releaseId: releaseId || undefined,
        }),
        listZipArchives({
          productId: productId || undefined,
          releaseId: releaseId || undefined,
        }),
      ]);
      setJobs(jobList);
      setArtifacts(artList);
      setArchives(archList);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load publishing jobs");
    }
  }, [productId, releaseId]);

  const refreshPreview = useCallback(async () => {
    if (!productId || !releaseId || !moduleId) {
      setPreviews([]);
      return;
    }
    try {
      const targetSubtopics =
        outputMode === "master" && subtopics.length > 0
          ? subtopics.map((s) => s.id)
          : selectedSubtopicIds;
      const data = await previewEligibleDocuments({
        productId,
        releaseId,
        topicId: moduleId,
        subtopicIds: targetSubtopics,
      });
      setPreviews(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to preview eligible documents");
    }
  }, [productId, releaseId, moduleId, outputMode, selectedSubtopicIds, subtopics]);

  useEffect(() => {
    void Promise.all([listSapProducts(), listPdfTemplates()]).then(([prods, tpls]) => {
      setProducts(prods);
      const defProd = prods.find((p) => p.code === "s4hana") ?? prods[0];
      if (defProd) setProductId(defProd.id);
      setTemplates(tpls);
      if (tpls[0]) setTemplateId(tpls[0].id);
    });
  }, []);

  useEffect(() => {
    if (!productId) return;
    void listProductReleases(productId).then((rels) => {
      setReleases(rels);
      const defRel = rels.find((r) => r.is_default) ?? rels[0];
      setReleaseId(defRel?.id ?? "");
    });
  }, [productId]);

  useEffect(() => {
    if (!productId) return;
    void listSapTopics({
      productId,
      releaseId: releaseId || undefined,
      topicType: "topic",
    }).then((mods) => {
      setModules(mods);
      setModuleId((prev) => (mods.some((m) => m.id === prev) ? prev : mods[0]?.id ?? ""));
    });
  }, [productId, releaseId]);

  useEffect(() => {
    if (!moduleId) {
      setSubtopics([]);
      setSelectedSubtopicIds([]);
      return;
    }
    void listTopicSubtopics(moduleId).then((subs) => {
      setSubtopics(subs);
      setSelectedSubtopicIds(subs[0] ? [subs[0].id] : []);
    });
  }, [moduleId]);

  useEffect(() => {
    void refreshPreview();
  }, [refreshPreview]);

  useEffect(() => {
    void refreshOutputs();
  }, [refreshOutputs]);

  function toggleSubtopic(id: string) {
    if (outputMode === "subtopic") {
      setSelectedSubtopicIds([id]);
      return;
    }
    setSelectedSubtopicIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function handleCreateArchive(opts: {
    publishingJobId?: string;
    artifactIds?: string[];
    entireRelease?: boolean;
  }) {
    if (!productId || !releaseId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const arch = await createZipArchive({
        product_id: productId,
        release_id: releaseId,
        publishing_job_id: opts.publishingJobId,
        artifact_ids: opts.artifactIds,
        entire_release: opts.entireRelease,
      });
      setNotice(`Queued ZIP archive ${arch.file_name} (${arch.status})`);
      await refreshOutputs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create ZIP archive");
    } finally {
      setBusy(false);
    }
  }

  const totalEligible = previews.reduce((acc, p) => acc + p.eligible_count, 0);

  async function handleGenerate() {
    if (!productId || !releaseId || !moduleId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const job = await startTopicPdfPublishing({
        product_id: productId,
        release_id: releaseId,
        topic_id: moduleId,
        subtopic_ids: selectedSubtopicIds,
        output_mode: outputMode,
        include_master: outputMode === "bulk" ? includeMaster : false,
        template_id: templateId || undefined,
      });
      setNotice(`Queued topic PDF publishing job ${job.id}`);
      await refreshOutputs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start PDF publishing");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dashboard-stack">
      <section className="card">
        <div className="card-header">
          <div>
            <h2>Sprint 4 — PDF Generation &amp; Publishing</h2>
            <p className="muted">
              Generate individual subtopic PDFs, module master PDFs, or bulk PDFs from human-approved documents
            </p>
          </div>
          <button
            className="btn"
            onClick={() => {
              void refreshPreview();
              void refreshOutputs();
            }}
            disabled={busy}
          >
            Refresh
          </button>
        </div>

        {error && <div className="alert alert-error">{error}</div>}
        {notice && (
          <div className="alert" style={{ background: "#eff6ff", border: "1px solid #bfdbfe", color: "#1e40af" }}>
            {notice}
          </div>
        )}

        <div className="inline-form">
          <select value={productId} onChange={(e) => setProductId(e.target.value)}>
            {products.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>

          <select value={releaseId} onChange={(e) => setReleaseId(e.target.value)}>
            {releases.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>

          <select value={moduleId} onChange={(e) => setModuleId(e.target.value)}>
            {modules.map((m) => (
              <option key={m.id} value={m.id}>
                {m.code} — {m.name}
              </option>
            ))}
          </select>

          <select
            value={outputMode}
            onChange={(e) => setOutputMode(e.target.value as "subtopic" | "master" | "bulk")}
          >
            <option value="subtopic">Individual Subtopic PDF</option>
            <option value="master">Module Master PDF</option>
            <option value="bulk">Bulk Subtopic PDFs</option>
          </select>

          <select value={templateId} onChange={(e) => setTemplateId(e.target.value)}>
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
        </div>

        {outputMode !== "master" && subtopics.length > 0 && (
          <div style={{ marginBottom: "1rem" }}>
            <p className="muted" style={{ marginBottom: "0.4rem" }}>
              <strong>
                {outputMode === "subtopic" ? "Select Subtopic:" : "Select Subtopics for Bulk Generation:"}
              </strong>
            </p>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem" }}>
              {subtopics.map((sub) => (
                <label
                  key={sub.id}
                  style={{
                    fontSize: "0.82rem",
                    display: "inline-flex",
                    gap: "0.3rem",
                    alignItems: "center",
                    border: "1px solid #cbd5e1",
                    borderRadius: "4px",
                    padding: "0.2rem 0.5rem",
                    background: "#f8fafc",
                  }}
                >
                  <input
                    type={outputMode === "subtopic" ? "radio" : "checkbox"}
                    name="sprint4_subtopic"
                    checked={selectedSubtopicIds.includes(sub.id)}
                    onChange={() => toggleSubtopic(sub.id)}
                  />
                  {sub.code} — {sub.name}
                </label>
              ))}
            </div>
            {outputMode === "bulk" && (
              <label style={{ display: "inline-flex", gap: "0.35rem", marginTop: "0.5rem", fontSize: "0.85rem" }}>
                <input
                  type="checkbox"
                  checked={includeMaster}
                  onChange={(e) => setIncludeMaster(e.target.checked)}
                />
                Also generate Module Master PDF
              </label>
            )}
          </div>
        )}

        {/* Eligibility Preview */}
        <div style={{ marginBottom: "1rem" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem" }}>
            <strong>Eligible Approved Documents Preview</strong>
            <span className={`status-pill ${totalEligible > 0 ? "status-ok" : "status-degraded"}`}>
              {totalEligible > 0 ? `Ready to generate (${totalEligible} eligible)` : "No approved documents available"}
            </span>
          </div>

          {previews.map((pv) => (
            <div key={pv.topic_id} className="dep-item" style={{ marginBottom: "0.5rem" }}>
              <div className="dep-top">
                <strong>
                  {pv.topic_code} — {pv.topic_name}
                </strong>
                <span className={`status-pill ${pv.status === "ready" ? "status-ok" : "status-degraded"}`}>
                  {pv.status === "ready" ? `${pv.eligible_count} Ready` : "No approved documents"}
                </span>
              </div>
              {pv.eligible_documents.length > 0 && (
                <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem", fontSize: "0.82rem" }}>
                  {pv.eligible_documents.map((d) => (
                    <li key={d.document_id}>
                      {d.title} (v{d.version_number}, {d.acquisition_method || "unknown"})
                    </li>
                  ))}
                </ul>
              )}
              {pv.excluded_documents.length > 0 && (
                <div className="muted" style={{ fontSize: "0.78rem", marginTop: "0.25rem" }}>
                  <strong>Excluded ({pv.excluded_count}):</strong>{" "}
                  {pv.excluded_documents.map((e) => `${e.title} [${e.reason}]`).join("; ")}
                </div>
              )}
            </div>
          ))}
        </div>

        <button
          className="btn"
          disabled={
            busy ||
            !productId ||
            !releaseId ||
            !moduleId ||
            totalEligible === 0 ||
            (outputMode !== "master" && selectedSubtopicIds.length === 0)
          }
          onClick={() => void handleGenerate()}
        >
          Generate Topic PDF
        </button>
      </section>

      <section className="card">
        <h2>Topic Publishing Jobs &amp; Results</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Outcome</th>
                <th>Per-Topic Results</th>
                <th>Error / Summary</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((j) => {
                const results = (j.payload_json?.results as PublishingResultItem[] | undefined) || [];
                return (
                  <tr key={j.id}>
                    <td>{j.status}</td>
                    <td>{j.outcome || "-"}</td>
                    <td style={{ fontSize: "0.8rem" }}>
                      {results.map((r, idx) => (
                        <div key={idx} style={{ marginBottom: "0.2rem" }}>
                          <strong>{r.topic_code || "Topic"}:</strong> {r.status}{" "}
                          {r.artifact_id && (
                            <a
                              href={getPublishedArtifactDownloadUrl(r.artifact_id)}
                              target="_blank"
                              rel="noreferrer"
                              className="btn-sm"
                            >
                              Download
                            </a>
                          )}
                        </div>
                      ))}
                      {results.length === 0 && "-"}
                    </td>
                    <td className="truncate-cell">
                      {j.error_message || "-"}
                      {j.status === "completed" &&
                        results.some((r) => r.status === "completed" && r.artifact_id) && (
                          <div style={{ marginTop: "0.25rem" }}>
                            <button
                              className="btn-sm"
                              disabled={busy}
                              onClick={() => void handleCreateArchive({ publishingJobId: j.id })}
                            >
                              Create ZIP Archive
                            </button>
                          </div>
                        )}
                    </td>
                  </tr>
                );
              })}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={4} className="muted">
                    No topic publishing jobs yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="card-header">
          <div>
            <h2>Previously Generated Topic PDFs</h2>
          </div>
          <div className="actions-cell">
            <button
              className="btn"
              disabled={busy || artifacts.length === 0 || !productId || !releaseId}
              onClick={() =>
                void handleCreateArchive({ artifactIds: artifacts.map((a) => a.id) })
              }
            >
              Create ZIP Archive ({artifacts.length})
            </button>
            <button
              className="btn"
              disabled={busy || !productId || !releaseId}
              onClick={() => void handleCreateArchive({ entireRelease: true })}
            >
              Create Release ZIP
            </button>
          </div>
        </div>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Title</th>
                <th>Type</th>
                <th>Version</th>
                <th>Size</th>
                <th>Download</th>
              </tr>
            </thead>
            <tbody>
              {artifacts.map((art) => (
                <tr key={art.id}>
                  <td className="truncate-cell">{art.title}</td>
                  <td>{art.artifact_type}</td>
                  <td>v{art.generation_number}</td>
                  <td>{(art.byte_size / 1024).toFixed(1)} KB</td>
                  <td>
                    <a
                      href={getPublishedArtifactDownloadUrl(art.id)}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-sm"
                    >
                      Download PDF
                    </a>
                  </td>
                </tr>
              ))}
              {artifacts.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No topic PDFs generated yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
      <section className="card">
        <h2>ZIP Archives &amp; Bulk Downloads</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Archive</th>
                <th>Status</th>
                <th>Included / Failed</th>
                <th>Size / Created</th>
                <th>Download</th>
              </tr>
            </thead>
            <tbody>
              {archives.map((arch) => (
                <tr key={arch.id}>
                  <td className="truncate-cell">
                    <strong>{arch.file_name}</strong>
                    {arch.error_message && (
                      <div className="muted" style={{ fontSize: "0.75rem" }}>
                        {arch.error_message}
                      </div>
                    )}
                  </td>
                  <td>
                    <span
                      className={`status-pill ${
                        arch.status === "completed"
                          ? "status-ok"
                          : arch.status === "failed"
                          ? "status-unhealthy"
                          : "status-degraded"
                      }`}
                    >
                      {arch.status}
                    </span>
                  </td>
                  <td>
                    {arch.included_count} / {arch.failed_count}
                  </td>
                  <td style={{ fontSize: "0.78rem" }}>
                    {(arch.byte_size / 1024).toFixed(1)} KB
                    <div className="muted">{new Date(arch.created_at).toLocaleString()}</div>
                  </td>
                  <td>
                    {(arch.status === "completed" || arch.status === "partial_success") && (
                      <a
                        href={getZipArchiveDownloadUrl(arch.id)}
                        target="_blank"
                        rel="noreferrer"
                        className="btn-sm"
                      >
                        Download ZIP
                      </a>
                    )}
                  </td>
                </tr>
              ))}
              {archives.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No ZIP archives created yet.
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

