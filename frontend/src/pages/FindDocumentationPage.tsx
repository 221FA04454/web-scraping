import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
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
  startTopicCollection,
  uploadTopicDocument,
  type CollectedDocument,
} from "../api/collections";
import type { JobItem } from "../api/ingestion";

const DOCUMENT_TYPES = [
  "Configuration Guide",
  "Functional Documentation",
  "Technical Documentation",
  "Implementation Guide",
  "Administration Guide",
  "User Guide",
  "Reference Documentation",
  "Transaction Code Reference",
];

interface CollectionResultSummary {
  requestName: string;
  productName: string;
  releaseName: string;
  moduleName: string;
  selectedTopicLabels: string[];
  statusLabel: string;
  statusCls: string;
  message: string;
  job?: JobItem;
}

export function FindDocumentationPage() {
  const [products, setProducts] = useState<SapProduct[]>([]);
  const [releases, setReleases] = useState<SapRelease[]>([]);
  const [modules, setModules] = useState<SapTopic[]>([]);
  const [subtopics, setSubtopics] = useState<SapTopic[]>([]);
  const [sources, setSources] = useState<RegistrySource[]>([]);
  const [moduleDocs, setModuleDocs] = useState<CollectedDocument[]>([]);

  const [productId, setProductId] = useState("");
  const [releaseId, setReleaseId] = useState("");
  const [moduleId, setModuleId] = useState("");
  const [scope, setScope] = useState<"complete" | "specific">("complete");
  const [selectedSubtopicIds, setSelectedSubtopicIds] = useState<string[]>([]);
  const [docType, setDocType] = useState(DOCUMENT_TYPES[0]);
  const [sourceId, setSourceId] = useState("");

  const [uploadTitle, setUploadTitle] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CollectionResultSummary | null>(null);

  const refreshModuleDocs = useCallback(async () => {
    if (!productId || !releaseId || !moduleId) return;
    try {
      const docs = await listCollectedDocuments({ productId, releaseId, topicId: moduleId });
      setModuleDocs(docs);
    } catch {
      // ignore background refresh error
    }
  }, [productId, releaseId, moduleId]);

  useEffect(() => {
    void listSapProducts().then((prods) => {
      setProducts(prods);
      const brim = prods.find((p) => p.code === "brim") ?? prods.find((p) => p.code === "s4hana") ?? prods[0];
      if (brim) setProductId(brim.id);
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
      (mods) => {
        setModules(mods);
        setModuleId((prev) => (mods.some((m) => m.id === prev) ? prev : mods[0]?.id ?? ""));
      }
    );
    void listRegistrySources({ productId, releaseId: releaseId || undefined }).then((srcs) => {
      setSources(srcs);
      setSourceId(srcs[0]?.id ?? "");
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
      setSelectedSubtopicIds(subs.map((s) => s.id));
    });
  }, [moduleId]);

  useEffect(() => {
    void refreshModuleDocs();
  }, [refreshModuleDocs]);

  const selectedProduct = products.find((p) => p.id === productId);
  const selectedRelease = releases.find((r) => r.id === releaseId);
  const selectedModule = modules.find((m) => m.id === moduleId);
  const selectedSource = sources.find((s) => s.id === sourceId);

  const effectiveSubtopicIds = useMemo(
    () => (scope === "complete" ? subtopics.map((s) => s.id) : selectedSubtopicIds),
    [scope, subtopics, selectedSubtopicIds]
  );

  const isSourceRestricted =
    selectedSource?.acquisition_method === "web_crawl" &&
    selectedSource.access_status !== "accessible";

  function toggleSubtopic(id: string) {
    setSelectedSubtopicIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function handleCollect() {
    if (!productId || !releaseId || !moduleId || !sourceId) return;
    setBusy(true);
    setError(null);
    const chosenLabels = subtopics
      .filter((s) => effectiveSubtopicIds.includes(s.id))
      .map((s) => s.name);

    try {
      const job = await startTopicCollection({
        product_id: productId,
        release_id: releaseId,
        topic_id: moduleId,
        subtopic_ids: effectiveSubtopicIds,
        source_id: sourceId,
      });
      setResult({
        requestName: `${selectedProduct?.name ?? "SAP"} — ${selectedModule?.name ?? "Module"}`,
        productName: selectedProduct?.name ?? "-",
        releaseName: selectedRelease?.name ?? "-",
        moduleName: selectedModule?.name ?? "-",
        selectedTopicLabels: chosenLabels.length > 0 ? chosenLabels : [selectedModule?.name ?? "All"],
        statusLabel: "Pending",
        statusCls: "status-pending",
        message: "Collection request queued. Check Collection Activity for live progress.",
        job,
      });
      await refreshModuleDocs();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Collection request could not start";
      setError(msg);
      setResult({
        requestName: `${selectedProduct?.name ?? "SAP"} — ${selectedModule?.name ?? "Module"}`,
        productName: selectedProduct?.name ?? "-",
        releaseName: selectedRelease?.name ?? "-",
        moduleName: selectedModule?.name ?? "-",
        selectedTopicLabels: chosenLabels,
        statusLabel: isSourceRestricted ? "Restricted" : "Failed",
        statusCls: isSourceRestricted ? "status-degraded" : "status-unhealthy",
        message: msg,
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload(e: FormEvent) {
    e.preventDefault();
    if (!productId || !releaseId || !moduleId || !uploadFile) return;
    setBusy(true);
    setError(null);
    const chosenLabels = subtopics
      .filter((s) => effectiveSubtopicIds.includes(s.id))
      .map((s) => s.name);

    try {
      const res = await uploadTopicDocument({
        product_id: productId,
        release_id: releaseId,
        topic_id: moduleId,
        subtopic_ids: effectiveSubtopicIds,
        title: uploadTitle.trim() || undefined,
        file: uploadFile,
      });
      setUploadTitle("");
      setUploadFile(null);
      await refreshModuleDocs();
      setResult({
        requestName: `${selectedProduct?.name ?? "SAP"} — ${docType}`,
        productName: selectedProduct?.name ?? "-",
        releaseName: selectedRelease?.name ?? "-",
        moduleName: selectedModule?.name ?? "-",
        selectedTopicLabels: chosenLabels,
        statusLabel: "Completed",
        statusCls: "status-ok",
        message: res.is_duplicate
          ? `Matched existing document "${res.document.title}" (v${res.version_number}).`
          : `Added "${res.document.title}" (v${res.version_number}) and extracted text.`,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  }

  // Category-wise document counts (from actual collected documents)
  const categoryCounts = useMemo(() => {
    return subtopics.map((sub) => {
      const count = moduleDocs.filter(
        (d) =>
          d.user_selected_topics.includes(sub.code) ||
          d.auto_detected_topics.includes(sub.code) ||
          d.human_approved_topics.includes(sub.code)
      ).length;
      return { sub, count };
    });
  }, [subtopics, moduleDocs]);

  const primaryModules = modules.filter((m) => m.code !== "BRIM_TCODE");
  const tcodeRefModule = modules.find((m) => m.code === "BRIM_TCODE");

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h2 className="page-title">Find Documentation</h2>
          <p className="page-subtitle">
            Choose an SAP product, module, and topic scope to collect permitted documentation
          </p>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <section className="card">
        <div className="form-grid">
          <div className="field-group">
            <label className="field-label" htmlFor="find-product">
              SAP Product
            </label>
            <select
              id="find-product"
              value={productId}
              onChange={(e) => setProductId(e.target.value)}
            >
              {products.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="find-release">
              Product Release
            </label>
            <select
              id="find-release"
              value={releaseId}
              onChange={(e) => setReleaseId(e.target.value)}
            >
              {releases.length === 0 && <option value="">No releases registered</option>}
              {releases.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name}
                </option>
              ))}
            </select>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="find-module">
              SAP Module
            </label>
            <select
              id="find-module"
              value={moduleId}
              onChange={(e) => setModuleId(e.target.value)}
            >
              {primaryModules.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
              {tcodeRefModule && (
                <option value={tcodeRefModule.id}>
                  Reference: {tcodeRefModule.name}
                </option>
              )}
            </select>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="find-doctype">
              Document Type
            </label>
            <select
              id="find-doctype"
              value={docType}
              onChange={(e) => setDocType(e.target.value)}
            >
              {DOCUMENT_TYPES.map((dt) => (
                <option key={dt} value={dt}>
                  {dt}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div style={{ marginBottom: "1rem" }}>
          <span className="field-label" style={{ display: "block", marginBottom: "0.45rem" }}>
            Collection Scope
          </span>
          <div className="pill-list">
            <label className="check-pill">
              <input
                type="radio"
                name="collection_scope"
                checked={scope === "complete"}
                onChange={() => setScope("complete")}
              />
              <span>Complete Category Collection ({subtopics.length} topics)</span>
            </label>
            <label className="check-pill">
              <input
                type="radio"
                name="collection_scope"
                checked={scope === "specific"}
                onChange={() => setScope("specific")}
              />
              <span>Specific Topic Collection</span>
            </label>
          </div>
        </div>

        {scope === "specific" && subtopics.length > 0 && (
          <div style={{ marginBottom: "1rem" }}>
            <span className="field-label" style={{ display: "block", marginBottom: "0.45rem" }}>
              Select Topics
            </span>
            <div className="pill-list">
              {subtopics.map((sub) => (
                <label key={sub.id} className="check-pill">
                  <input
                    type="checkbox"
                    checked={selectedSubtopicIds.includes(sub.id)}
                    onChange={() => toggleSubtopic(sub.id)}
                  />
                  <span>{sub.name}</span>
                </label>
              ))}
            </div>
          </div>
        )}

        <div className="field-group" style={{ marginBottom: "1rem" }}>
          <label className="field-label" htmlFor="find-source">
            Documentation Source
          </label>
          <select
            id="find-source"
            value={sourceId}
            onChange={(e) => setSourceId(e.target.value)}
          >
            {sources.length === 0 && <option value="">No external source registered</option>}
            {sources.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} ({s.access_status === "accessible" ? "Accessible" : "Restricted by site policy"})
              </option>
            ))}
          </select>
        </div>

        {isSourceRestricted && selectedSource && (
          <div className="alert alert-warn">
            <strong>Automated collection is restricted for {selectedSource.name}:</strong>{" "}
            The official portal currently disallows automated web crawling in its{" "}
            <code>robots.txt</code> policy. You can still upload authorized PDF, HTML, XML, or TXT
            files below.
          </div>
        )}

        <div className="actions-cell">
          <button
            type="button"
            className="btn btn-primary"
            disabled={
              busy ||
              !productId ||
              !releaseId ||
              !moduleId ||
              !sourceId ||
              isSourceRestricted ||
              effectiveSubtopicIds.length === 0
            }
            onClick={() => void handleCollect()}
          >
            Find and Collect Documents
          </button>
        </div>
      </section>

      <section className="card">
        <h2>Upload Authorized Documentation</h2>
        <p className="muted" style={{ marginBottom: "1rem" }}>
          Add official SAP PDF, HTML, XML, or TXT files directly to{" "}
          <strong>{selectedProduct?.name || "SAP"}</strong> /{" "}
          <strong>{selectedModule?.name || "Module"}</strong>
        </p>

        <form className="inline-form" onSubmit={(e) => void handleUpload(e)}>
          <input
            type="text"
            placeholder="Document Title (optional)"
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
            type="submit"
            className="btn btn-primary"
            disabled={busy || !uploadFile || !releaseId || !moduleId}
          >
            Upload &amp; Organize Document
          </button>
        </form>
      </section>

      {result && (
        <section className="card">
          <div className="card-header">
            <div>
              <h2>Collection Results: {result.requestName}</h2>
              <p className="muted">
                {result.productName} | {result.releaseName} | {result.moduleName}
              </p>
            </div>
            <span className={`status-pill ${result.statusCls}`}>{result.statusLabel}</span>
          </div>
          <p className="muted" style={{ marginBottom: "0.85rem" }}>
            {result.message}
          </p>
          <div className="detail-grid">
            <div className="detail-item">
              <small>Selected Topics</small>
              <strong>{result.selectedTopicLabels.join(", ") || "-"}</strong>
            </div>
            <div className="detail-item">
              <small>Documents Retrieved in Module</small>
              <strong>{moduleDocs.length}</strong>
            </div>
            <div className="detail-item">
              <small>Requiring Review</small>
              <strong>
                {moduleDocs.filter((d) => d.human_approved_topics.length === 0).length}
              </strong>
            </div>
          </div>
        </section>
      )}

      {categoryCounts.length > 0 && (
        <section className="card">
          <h2>
            {selectedProduct?.name || "SAP"} — {selectedModule?.name || "Module"} Categories
          </h2>
          <p className="muted" style={{ marginBottom: "1rem" }}>
            Actual collected document counts per topic category
          </p>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Category / Topic</th>
                  <th>Documents</th>
                </tr>
              </thead>
              <tbody>
                {categoryCounts.map(({ sub, count }, idx) => (
                  <tr key={sub.id}>
                    <td>{idx + 1}</td>
                    <td>{sub.name}</td>
                    <td>
                      <strong>{count}</strong>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

