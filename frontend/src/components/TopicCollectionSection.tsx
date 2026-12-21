import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  listProductReleases,
  listRegistrySources,
  listSapProducts,
  listSapTopics,
  listTopicSubtopics,
  type RegistrySource,
  type SapProduct,
  type SapRelease,
  type SapTopic,
} from "../api/catalogue";
import {
  listCollectedDocuments,
  listCollectionJobs,
  startTopicCollection,
  uploadTopicDocument,
  type CollectedDocument,
} from "../api/collections";
import { getDocumentDownloadUrl, type JobItem } from "../api/ingestion";

export function TopicCollectionSection() {
  const [products, setProducts] = useState<SapProduct[]>([]);
  const [releases, setReleases] = useState<SapRelease[]>([]);
  const [topics, setTopics] = useState<SapTopic[]>([]);
  const [subtopics, setSubtopics] = useState<SapTopic[]>([]);
  const [sources, setSources] = useState<RegistrySource[]>([]);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [collectedDocs, setCollectedDocs] = useState<CollectedDocument[]>([]);

  const [productId, setProductId] = useState("");
  const [releaseId, setReleaseId] = useState("");
  const [topicId, setTopicId] = useState("");
  const [selectedSubtopicIds, setSelectedSubtopicIds] = useState<string[]>([]);
  const [sourceId, setSourceId] = useState("");
  const [uploadTitle, setUploadTitle] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refreshResults = useCallback(async () => {
    try {
      const [jobList, docList] = await Promise.all([
        listCollectionJobs(),
        listCollectedDocuments({
          productId: productId || undefined,
          releaseId: releaseId || undefined,
          topicId: topicId || undefined,
        }),
      ]);
      setJobs(jobList);
      setCollectedDocs(docList);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load collection results");
    }
  }, [productId, releaseId, topicId]);

  useEffect(() => {
    void listSapProducts().then((prods) => {
      setProducts(prods);
      const def = prods.find((p) => p.code === "s4hana") ?? prods[0];
      if (def) setProductId(def.id);
    });
  }, []);

  useEffect(() => {
    if (!productId) return;
    void listProductReleases(productId).then((rels) => {
      setReleases(rels);
      const def = rels.find((r) => r.is_default) ?? rels[0];
      setReleaseId(def?.id ?? "");
    });
  }, [productId]);

  useEffect(() => {
    if (!productId) return;
    void listSapTopics({ productId, releaseId: releaseId || undefined, topicType: "topic" }).then(
      (t) => {
        setTopics(t);
        setTopicId((prev) => (t.some((x) => x.id === prev) ? prev : t[0]?.id ?? ""));
      }
    );
    void listRegistrySources({ productId, releaseId: releaseId || undefined }).then((srcs) => {
      setSources(srcs);
      setSourceId(srcs[0]?.id ?? "");
    });
  }, [productId, releaseId]);

  useEffect(() => {
    if (!topicId) {
      setSubtopics([]);
      setSelectedSubtopicIds([]);
      return;
    }
    void listTopicSubtopics(topicId).then((subs) => {
      setSubtopics(subs);
      setSelectedSubtopicIds([]);
    });
  }, [topicId]);

  useEffect(() => {
    void refreshResults();
  }, [refreshResults]);

  const selectedSource = sources.find((s) => s.id === sourceId);
  const isSourceRestricted =
    selectedSource?.acquisition_method === "web_crawl" &&
    selectedSource.access_status !== "accessible";

  function toggleSubtopic(id: string) {
    setSelectedSubtopicIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function handleStartCollection() {
    if (!productId || !releaseId || !topicId || !sourceId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const job = await startTopicCollection({
        product_id: productId,
        release_id: releaseId,
        topic_id: topicId,
        subtopic_ids: selectedSubtopicIds,
        source_id: sourceId,
      });
      setNotice(`Queued topic collection job ${job.id}`);
      await refreshResults();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start collection");
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload(e: FormEvent) {
    e.preventDefault();
    if (!productId || !releaseId || !topicId || !uploadFile) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await uploadTopicDocument({
        product_id: productId,
        release_id: releaseId,
        topic_id: topicId,
        subtopic_ids: selectedSubtopicIds,
        title: uploadTitle.trim() || undefined,
        file: uploadFile,
      });
      setNotice(
        res.is_duplicate
          ? `Uploaded file matched existing document v${res.version_number} (mapped to topic).`
          : `Uploaded and extracted "${res.document.title}" (v${res.version_number}).`
      );
      setUploadTitle("");
      setUploadFile(null);
      await refreshResults();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dashboard-stack">
      <section className="card">
        <div className="card-header">
          <div>
            <h2>Sprint 2 — Topic-Based Collection Workflow</h2>
            <p className="muted">
              Select Product, Release, Topic, Subtopics, and Source or upload official SAP docs
            </p>
          </div>
          <button className="btn" onClick={() => void refreshResults()} disabled={busy}>
            Refresh Workflow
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
            {releases.length === 0 && <option value="">No releases</option>}
            {releases.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>

          <select value={topicId} onChange={(e) => setTopicId(e.target.value)}>
            {topics.map((t) => (
              <option key={t.id} value={t.id}>
                {t.code} — {t.name}
              </option>
            ))}
          </select>

          <select value={sourceId} onChange={(e) => setSourceId(e.target.value)}>
            {sources.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} [{s.acquisition_method} / {s.access_status}]
              </option>
            ))}
          </select>

          <button
            className="btn"
            type="button"
            disabled={busy || !sourceId || !releaseId || !topicId || isSourceRestricted}
            onClick={() => void handleStartCollection()}
          >
            Start Source Collection
          </button>
        </div>

        {isSourceRestricted && selectedSource && (
          <p className="muted" style={{ color: "#9a3412", marginBottom: "0.75rem" }}>
            Web crawling is disabled for <strong>{selectedSource.name}</strong> (status:{" "}
            <code>{selectedSource.access_status}</code>; <code>robots.txt</code> enforced). Use{" "}
            <strong>Upload Official Document</strong> below or an approved API/download source.
          </p>
        )}

        {subtopics.length > 0 && (
          <div style={{ marginBottom: "1rem" }}>
            <p className="muted" style={{ marginBottom: "0.4rem" }}>
              <strong>Select Subtopics (optional):</strong>
            </p>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "0.65rem" }}>
              {subtopics.map((sub) => (
                <label key={sub.id} style={{ fontSize: "0.85rem", display: "flex", gap: "0.3rem", alignItems: "center" }}>
                  <input
                    type="checkbox"
                    checked={selectedSubtopicIds.includes(sub.id)}
                    onChange={() => toggleSubtopic(sub.id)}
                  />
                  {sub.code} — {sub.name}
                </label>
              ))}
            </div>
          </div>
        )}

        <form className="inline-form" onSubmit={(e) => void handleUpload(e)}>
          <input
            type="text"
            placeholder="Optional Document Title"
            value={uploadTitle}
            onChange={(e) => setUploadTitle(e.target.value)}
          />
          <input
            type="file"
            accept=".pdf,.html,.htm,.xml,.txt"
            onChange={(e) => setUploadFile(e.target.files?.[0] ?? null)}
            required
          />
          <button
            className="btn"
            type="submit"
            disabled={busy || !uploadFile || !releaseId || !topicId}
          >
            Upload Official Document
          </button>
        </form>
      </section>

      <section className="card">
        <h2>Topic Collection Jobs</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Outcome</th>
                <th>Details / Error</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((j) => (
                <tr key={j.id}>
                  <td>{j.status}</td>
                  <td>{j.outcome || "-"}</td>
                  <td className="truncate-cell">{j.error_message || "-"}</td>
                </tr>
              ))}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={3} className="muted">
                    No topic collection jobs yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>Collected Documents by Topic</h2>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Title</th>
                <th>Method</th>
                <th>Topics / Subtopics</th>
                <th>Extraction</th>
                <th>Original</th>
              </tr>
            </thead>
            <tbody>
              {collectedDocs.map((doc) => (
                <tr key={doc.id}>
                  <td className="truncate-cell">{doc.title}</td>
                  <td>{doc.acquisition_method || "-"}</td>
                  <td style={{ fontSize: "0.78rem" }}>
                    <div>
                      <strong>Selected:</strong> {doc.user_selected_topics.join(", ") || "-"}
                    </div>
                    <div>
                      <strong>Detected:</strong> {doc.auto_detected_topics.join(", ") || "-"}
                    </div>
                    <div>
                      <strong>Approved:</strong> {doc.human_approved_topics.join(", ") || "-"}
                    </div>
                  </td>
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
              {collectedDocs.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No documents collected for this selection yet.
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

