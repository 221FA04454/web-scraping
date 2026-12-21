import { useCallback, useEffect, useState } from "react";
import { listSapTopics, type SapTopic } from "../api/catalogue";
import {
  analyzeDocument,
  getClassificationDocDetail,
  submitClassificationReview,
  type ClassificationDocDetail,
} from "../api/classification";
import { apiGet } from "../api/client";
import { getDocumentDownloadUrl, type DocumentItem } from "../api/ingestion";
import { listPublishedArtifacts, type TopicPdfArtifact } from "../api/publishing";

interface DocumentDetailPageProps {
  documentId: string;
  onBack: () => void;
}

export function DocumentDetailPage({ documentId, onBack }: DocumentDetailPageProps) {
  const [docMeta, setDocMeta] = useState<DocumentItem | null>(null);
  const [detail, setDetail] = useState<ClassificationDocDetail | null>(null);
  const [allTopics, setAllTopics] = useState<SapTopic[]>([]);
  const [relatedPdfs, setRelatedPdfs] = useState<TopicPdfArtifact[]>([]);
  const [correctedIds, setCorrectedIds] = useState<string[]>([]);
  const [reviewerName, setReviewerName] = useState("Reviewer");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [dm, cd, topics, arts] = await Promise.all([
        apiGet<DocumentItem>(`/api/v1/documents/${documentId}`),
        getClassificationDocDetail(documentId),
        listSapTopics({}),
        listPublishedArtifacts({}),
      ]);
      setDocMeta(dm);
      setDetail(cd);
      setAllTopics(topics);
      setRelatedPdfs(
        arts.filter((a) => {
          const ids = a.metadata_json?.source_document_ids;
          return Array.isArray(ids) && ids.includes(documentId);
        })
      );
      const initial =
        cd.human_approved_topics.length > 0
          ? cd.human_approved_topics.map((t) => t.topic_id)
          : cd.auto_detected_topics.map((t) => t.topic_id);
      setCorrectedIds(initial);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load document details");
    }
  }, [documentId]);

  useEffect(() => {
    void load();
  }, [load]);

  function toggleTopic(id: string) {
    setCorrectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function runReviewAction(fn: () => Promise<unknown>, successMsg: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(successMsg);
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
          <h2 className="page-title">{detail?.title || docMeta?.title || "Document Details"}</h2>
          <p className="page-subtitle">
            Metadata, extracted content, classification evidence, and approval status
          </p>
        </div>
        <div className="actions-cell">
          <button type="button" className="btn btn-secondary" onClick={onBack}>
            Back to My Documents
          </button>
          <a
            href={getDocumentDownloadUrl(documentId)}
            target="_blank"
            rel="noreferrer"
            className="btn btn-primary"
          >
            Download Original
          </a>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {notice && <div className="alert alert-info">{notice}</div>}

      {docMeta && detail && (
        <>
          <section className="card">
            <h2>Document Overview</h2>
            <div className="detail-grid" style={{ marginTop: "0.75rem" }}>
              <div className="detail-item">
                <small>SAP Product &amp; Release</small>
                <strong>
                  {(docMeta.sap_product_category || "Unknown").toUpperCase()} /{" "}
                  {detail.detected_release || "Unknown"}
                </strong>
              </div>
              <div className="detail-item">
                <small>Detected Module &amp; Category</small>
                <strong>
                  {detail.detected_module || "Unknown"} ({detail.document_category || "Unknown"})
                </strong>
              </div>
              <div className="detail-item">
                <small>Original Format &amp; Version</small>
                <strong>
                  {docMeta.document_type.toUpperCase()} (v{detail.current_version_number ?? 1})
                </strong>
              </div>
              <div className="detail-item">
                <small>Source</small>
                <strong>{docMeta.canonical_url || "User-Uploaded File"}</strong>
              </div>
              <div className="detail-item">
                <small>Extraction Status</small>
                <strong>{docMeta.extraction_status}</strong>
              </div>
              <div className="detail-item">
                <small>Classification &amp; Approval</small>
                <strong>
                  {detail.analysis_status} / {detail.review_status}
                </strong>
              </div>
              <div className="detail-item">
                <small>Published PDF Availability</small>
                <strong>
                  {relatedPdfs.length > 0
                    ? `${relatedPdfs.length} PDF collection(s) include this document`
                    : "Not yet included in a published PDF"}
                </strong>
              </div>
              <div className="detail-item">
                <small>Last Updated</small>
                <strong>{new Date(docMeta.updated_at).toLocaleString()}</strong>
              </div>
            </div>
            <p className="muted" style={{ marginTop: "0.85rem", fontSize: "0.8rem" }}>
              Search Index / Chunking / Embeddings: Not implemented in this version.
            </p>
          </section>

          <section className="card">
            <div className="card-header">
              <div>
                <h2>Topic Classification &amp; Approval</h2>
                <p className="muted">
                  Uploaded selections are kept separate from rule-based suggestions and human-approved topics
                </p>
              </div>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={busy}
                onClick={() =>
                  void runReviewAction(
                    () => analyzeDocument(documentId),
                    "Reanalysis queued. Refresh shortly for updated results."
                  )
                }
              >
                Re-run Analysis
              </button>
            </div>

            <div className="detail-grid" style={{ marginBottom: "1rem" }}>
              <div className="detail-item">
                <small>Selected During Upload</small>
                <strong>
                  {detail.user_selected_topics.map((t) => t.topic_name).join(", ") || "None"}
                </strong>
              </div>
              <div className="detail-item">
                <small>Automatically Detected</small>
                <strong>
                  {detail.auto_detected_topics
                    .map((t) => `${t.topic_name} (${Math.round((t.confidence_score ?? 0) * 100)}%)`)
                    .join(", ") || "None"}
                </strong>
              </div>
              <div className="detail-item">
                <small>Human-Approved Topics</small>
                <strong>
                  {detail.human_approved_topics.map((t) => t.topic_name).join(", ") || "Awaiting approval"}
                </strong>
              </div>
            </div>

            {detail.auto_detected_topics.length > 0 && (
              <div style={{ marginBottom: "1rem" }}>
                <span className="field-label" style={{ display: "block", marginBottom: "0.4rem" }}>
                  Supporting Evidence
                </span>
                {detail.auto_detected_topics.map((t) => (
                  <div key={t.topic_id} className="dep-item" style={{ marginBottom: "0.4rem" }}>
                    <strong>{t.topic_name}</strong>
                    <div className="muted" style={{ fontSize: "0.8rem" }}>
                      {String((t.evidence_json?.explanation as string | undefined) || "")}
                    </div>
                  </div>
                ))}
              </div>
            )}

            <div style={{ marginBottom: "1rem" }}>
              <span className="field-label" style={{ display: "block", marginBottom: "0.4rem" }}>
                Approve or Correct Topics
              </span>
              <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
                {allTopics
                  .filter((t) => t.topic_type === "topic")
                  .map((parent) => {
                    const subs = allTopics.filter((c) => c.parent_topic_id === parent.id);
                    return (
                      <div key={parent.id} className="dep-item">
                        <label style={{ fontWeight: 600, display: "inline-flex", gap: "0.35rem" }}>
                          <input
                            type="checkbox"
                            checked={correctedIds.includes(parent.id)}
                            onChange={() => toggleTopic(parent.id)}
                          />
                          {parent.name}
                        </label>
                        {subs.length > 0 && (
                          <div className="pill-list" style={{ marginTop: "0.4rem", paddingLeft: "1.2rem" }}>
                            {subs.map((sub) => (
                              <label key={sub.id} className="check-pill">
                                <input
                                  type="checkbox"
                                  checked={correctedIds.includes(sub.id)}
                                  onChange={() => toggleTopic(sub.id)}
                                />
                                <span>{sub.name}</span>
                              </label>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
              </div>
            </div>

            <div className="inline-form">
              <input
                type="text"
                value={reviewerName}
                onChange={(e) => setReviewerName(e.target.value)}
                placeholder="Reviewer Name"
              />
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy || correctedIds.length === 0}
                onClick={() =>
                  void runReviewAction(
                    () =>
                      submitClassificationReview(documentId, {
                        decision: "approved",
                        reviewer_name: reviewerName,
                        approved_topic_ids: correctedIds,
                      }),
                    "Approved topics saved."
                  )
                }
              >
                Approve Selected Topics
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={busy}
                onClick={() =>
                  void runReviewAction(
                    () =>
                      submitClassificationReview(documentId, {
                        decision: "rejected",
                        reviewer_name: reviewerName,
                      }),
                    "Classification rejected."
                  )
                }
              >
                Reject
              </button>
            </div>
          </section>

          <section className="card">
            <h2>Extracted Content Preview</h2>
            <pre
              style={{
                background: "#f8fafc",
                border: "1px solid #e2e8f0",
                padding: "0.85rem",
                borderRadius: "6px",
                maxHeight: "260px",
                overflow: "auto",
                fontSize: "0.82rem",
                whiteSpace: "pre-wrap",
              }}
            >
              {detail.extracted_text_preview || "No extracted text available."}
            </pre>
          </section>
        </>
      )}
    </div>
  );
}

