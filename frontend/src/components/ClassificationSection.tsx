import { useCallback, useEffect, useState } from "react";
import { listSapTopics, type SapTopic } from "../api/catalogue";
import {
  analyzeDocument,
  analyzePendingBatch,
  fetchClassificationStatistics,
  getClassificationDocDetail,
  listClassificationDocuments,
  submitClassificationReview,
  type ClassificationDocDetail,
  type ClassificationDocSummary,
  type ClassificationStatistics,
} from "../api/classification";

export function ClassificationSection() {
  const [stats, setStats] = useState<ClassificationStatistics | null>(null);
  const [docs, setDocs] = useState<ClassificationDocSummary[]>([]);
  const [allTopics, setAllTopics] = useState<SapTopic[]>([]);
  const [inspected, setInspected] = useState<ClassificationDocDetail | null>(null);
  const [correctedTopicIds, setCorrectedTopicIds] = useState<string[]>([]);
  const [reviewerName, setReviewerName] = useState("sap-reviewer");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [s, d, t] = await Promise.all([
        fetchClassificationStatistics(),
        listClassificationDocuments(),
        listSapTopics({}),
      ]);
      setStats(s);
      setDocs(d);
      setAllTopics(t);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load classification data");
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function runAction(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await loadAll();
      if (inspected) {
        const updated = await getClassificationDocDetail(inspected.document_id);
        setInspected(updated);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Classification action failed");
    } finally {
      setBusy(false);
    }
  }

  async function handleInspect(docId: string) {
    setBusy(true);
    setError(null);
    try {
      const detail = await getClassificationDocDetail(docId);
      setInspected(detail);
      const initialIds =
        detail.human_approved_topics.length > 0
          ? detail.human_approved_topics.map((t) => t.topic_id)
          : detail.auto_detected_topics.map((t) => t.topic_id);
      setCorrectedTopicIds(initialIds);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load document detail");
    } finally {
      setBusy(false);
    }
  }

  function toggleCorrectionTopic(topicId: string) {
    setCorrectedTopicIds((prev) =>
      prev.includes(topicId) ? prev.filter((x) => x !== topicId) : [...prev, topicId]
    );
  }

  return (
    <div className="dashboard-stack">
      <section className="card">
        <div className="card-header">
          <div>
            <h2>Sprint 3 — Document Classification &amp; Version Validation</h2>
            <p className="muted">
              Rule-based SAP content analysis, evidence inspection, manual review, and conflict detection
            </p>
          </div>
          <div className="actions-cell">
            <button className="btn" onClick={() => void runAction(() => analyzePendingBatch())} disabled={busy}>
              Analyze Pending
            </button>
            <button className="btn" onClick={() => void loadAll()} disabled={busy}>
              Refresh
            </button>
          </div>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        {stats && (
          <div className="stats-grid" style={{ marginBottom: "1rem" }}>
            <div className="stat-box">
              <span className="stat-label">Awaiting Analysis</span>
              <strong className="stat-value">{stats.awaiting_analysis}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Analysis Completed</span>
              <strong className="stat-value">{stats.analysis_completed}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Awaiting Manual Review</span>
              <strong className="stat-value">{stats.awaiting_manual_review}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Approved Mappings</span>
              <strong className="stat-value">{stats.approved_mappings}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Duplicate Documents</span>
              <strong className="stat-value">{stats.duplicate_documents}</strong>
            </div>
            <div className="stat-box">
              <span className="stat-label">Version Conflicts</span>
              <strong className="stat-value">{stats.version_conflicts}</strong>
            </div>
          </div>
        )}

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Document</th>
                <th>Module / Cat</th>
                <th>Selected vs Detected vs Approved</th>
                <th>Confidence / Review</th>
                <th>Version / Conflict</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {docs.map((doc) => (
                <tr key={doc.document_id}>
                  <td className="truncate-cell">
                    <strong>{doc.title}</strong>
                    <div className="muted" style={{ fontSize: "0.75rem" }}>
                      {doc.sap_product_category || "-"} | {doc.detected_release || "unknown"} |{" "}
                      {doc.analysis_status}
                    </div>
                  </td>
                  <td>
                    {doc.detected_module || "-"} / {doc.document_category || "-"}
                  </td>
                  <td style={{ fontSize: "0.78rem" }}>
                    <div>
                      <strong>Sel:</strong>{" "}
                      {doc.user_selected_topics.map((t) => t.topic_code).join(", ") || "-"}
                    </div>
                    <div>
                      <strong>Det:</strong>{" "}
                      {doc.auto_detected_topics
                        .map((t) => `${t.topic_code}(${(t.confidence_score ?? 0).toFixed(2)})`)
                        .join(", ") || "-"}
                    </div>
                    <div>
                      <strong>App:</strong>{" "}
                      {doc.human_approved_topics.map((t) => t.topic_code).join(", ") || "-"}
                    </div>
                  </td>
                  <td>
                    <div>
                      {doc.overall_confidence !== null ? `${(doc.overall_confidence * 100).toFixed(0)}%` : "-"}{" "}
                      <span
                        className={`status-pill ${
                          doc.review_status === "approved"
                            ? "status-ok"
                            : doc.review_status === "rejected"
                            ? "status-unhealthy"
                            : "status-degraded"
                        }`}
                      >
                        {doc.review_status}
                      </span>
                    </div>
                  </td>
                  <td style={{ fontSize: "0.78rem" }}>
                    v{doc.current_version_number ?? 1}
                    {doc.version_conflict_status !== "none" && (
                      <div style={{ color: "#b91c1c" }}>{doc.version_conflict_status}</div>
                    )}
                  </td>
                  <td className="actions-cell">
                    <button
                      className="btn-sm"
                      disabled={busy}
                      onClick={() => void handleInspect(doc.document_id)}
                    >
                      Inspect
                    </button>
                    <button
                      className="btn-sm"
                      disabled={busy}
                      onClick={() => void runAction(() => analyzeDocument(doc.document_id))}
                    >
                      Reanalyze
                    </button>
                    {doc.auto_detected_topics.length > 0 && (
                      <button
                        className="btn-sm"
                        disabled={busy}
                        onClick={() =>
                          void runAction(() =>
                            submitClassificationReview(doc.document_id, {
                              decision: "approved",
                              reviewer_name: reviewerName,
                            })
                          )
                        }
                      >
                        Approve
                      </button>
                    )}
                    <button
                      className="btn-sm btn-danger"
                      disabled={busy}
                      onClick={() =>
                        void runAction(() =>
                          submitClassificationReview(doc.document_id, {
                            decision: "rejected",
                            reviewer_name: reviewerName,
                          })
                        )
                      }
                    >
                      Reject
                    </button>
                  </td>
                </tr>
              ))}
              {docs.length === 0 && (
                <tr>
                  <td colSpan={6} className="muted">
                    No documents ingested yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {inspected && (
        <section className="card">
          <div className="card-header">
            <div>
              <h2>Inspect &amp; Correct: {inspected.title}</h2>
              <p className="muted">
                Method: {inspected.classification_method || "rule_based_v1"} | Review:{" "}
                {inspected.review_status} | Conflict: {inspected.version_conflict_status}
              </p>
            </div>
            <button className="btn" onClick={() => setInspected(null)}>
              Close
            </button>
          </div>

          {inspected.version_conflict_details && (
            <div className="alert alert-error">{inspected.version_conflict_details}</div>
          )}

          <div style={{ marginBottom: "1rem" }}>
            <strong>Supporting Evidence (Detected Topics):</strong>
            {inspected.auto_detected_topics.map((t) => (
              <div key={t.topic_id} className="dep-item" style={{ marginTop: "0.4rem" }}>
                <strong>
                  {t.topic_code} — {t.topic_name}
                </strong>{" "}
                (confidence: {(t.confidence_score ?? 0).toFixed(2)})
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  {String((t.evidence_json?.explanation as string | undefined) || "")}
                </div>
              </div>
            ))}
          </div>

          <div style={{ marginBottom: "1rem" }}>
            <strong>Correct Approved Topics:</strong>
            <p className="muted" style={{ fontSize: "0.8rem", margin: "0.25rem 0 0.5rem" }}>
              Select only the topics/subtopics supported by the document content. Selected:{" "}
              <code>
                {allTopics
                  .filter((t) => correctedTopicIds.includes(t.id))
                  .map((t) => `${t.code} (${t.name})`)
                  .join(", ") || "None"}
              </code>
            </p>
            <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
              {allTopics
                .filter((t) => t.topic_type === "topic")
                .map((parent) => {
                  const children = allTopics.filter((c) => c.parent_topic_id === parent.id);
                  return (
                    <div
                      key={parent.id}
                      style={{
                        border: "1px solid #e2e8f0",
                        borderRadius: "6px",
                        padding: "0.6rem 0.75rem",
                        background: "#f8fafc",
                      }}
                    >
                      <label
                        style={{
                          fontSize: "0.85rem",
                          fontWeight: 600,
                          display: "inline-flex",
                          gap: "0.4rem",
                          alignItems: "center",
                          marginBottom: children.length > 0 ? "0.45rem" : 0,
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={correctedTopicIds.includes(parent.id)}
                          onChange={() => toggleCorrectionTopic(parent.id)}
                        />
                        <span>
                          {parent.code} — {parent.name}
                        </span>
                      </label>
                      {children.length > 0 && (
                        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", paddingLeft: "1.25rem" }}>
                          {children.map((sub) => (
                            <label
                              key={sub.id}
                              style={{
                                fontSize: "0.8rem",
                                display: "inline-flex",
                                gap: "0.35rem",
                                alignItems: "center",
                                background: "#ffffff",
                                border: "1px solid #cbd5e1",
                                borderRadius: "4px",
                                padding: "0.2rem 0.5rem",
                              }}
                            >
                              <input
                                type="checkbox"
                                checked={correctedTopicIds.includes(sub.id)}
                                onChange={() => toggleCorrectionTopic(sub.id)}
                              />
                              <span>
                                {sub.code} — {sub.name}
                              </span>
                            </label>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
            </div>
            <div className="inline-form" style={{ marginTop: "0.75rem" }}>
              <input
                type="text"
                value={reviewerName}
                onChange={(e) => setReviewerName(e.target.value)}
                placeholder="Reviewer Name"
              />
              <button
                className="btn"
                disabled={busy || correctedTopicIds.length === 0}
                onClick={() =>
                  void runAction(() =>
                    submitClassificationReview(inspected.document_id, {
                      decision: "approved",
                      reviewer_name: reviewerName,
                      approved_topic_ids: correctedTopicIds,
                      comments: "Manual topic correction and approval via dashboard",
                    })
                  )
                }
              >
                Save Corrected Topics
              </button>
            </div>
          </div>

          <div>
            <strong>Extracted Text Preview:</strong>
            <pre
              style={{
                background: "#f8fafc",
                border: "1px solid #e2e8f0",
                padding: "0.75rem",
                borderRadius: "6px",
                maxHeight: "220px",
                overflow: "auto",
                fontSize: "0.8rem",
                whiteSpace: "pre-wrap",
              }}
            >
              {inspected.extracted_text_preview || "No extracted text available."}
            </pre>
          </div>
        </section>
      )}
    </div>
  );
}

