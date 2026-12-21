import { useCallback, useEffect, useState } from "react";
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

export function SapCatalogueSection() {
  const [products, setProducts] = useState<SapProduct[]>([]);
  const [releases, setReleases] = useState<SapRelease[]>([]);
  const [topics, setTopics] = useState<SapTopic[]>([]);
  const [subtopics, setSubtopics] = useState<SapTopic[]>([]);
  const [sources, setSources] = useState<RegistrySource[]>([]);

  const [selectedProductId, setSelectedProductId] = useState("");
  const [selectedReleaseId, setSelectedReleaseId] = useState("");
  const [selectedTopicId, setSelectedTopicId] = useState("");
  const [error, setError] = useState<string | null>(null);

  const loadProducts = useCallback(async () => {
    setError(null);
    try {
      const prods = await listSapProducts();
      setProducts(prods);
      const defaultProd = prods.find((p) => p.code === "s4hana") ?? prods[0];
      if (defaultProd && !selectedProductId) {
        setSelectedProductId(defaultProd.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load SAP product catalogue");
    }
  }, [selectedProductId]);

  useEffect(() => {
    void loadProducts();
  }, [loadProducts]);

  useEffect(() => {
    if (!selectedProductId) {
      setReleases([]);
      setSelectedReleaseId("");
      return;
    }
    void listProductReleases(selectedProductId)
      .then((rels) => {
        setReleases(rels);
        const defRel = rels.find((r) => r.is_default) ?? rels[0];
        setSelectedReleaseId(defRel?.id ?? "");
      })
      .catch(() => setReleases([]));
  }, [selectedProductId]);

  useEffect(() => {
    if (!selectedProductId) {
      setTopics([]);
      setSources([]);
      return;
    }
    void listSapTopics({
      productId: selectedProductId,
      releaseId: selectedReleaseId || undefined,
      topicType: "topic",
    })
      .then((t) => {
        setTopics(t);
        setSelectedTopicId((prev) => (t.some((x) => x.id === prev) ? prev : t[0]?.id ?? ""));
      })
      .catch(() => setTopics([]));

    void listRegistrySources({
      productId: selectedProductId,
      releaseId: selectedReleaseId || undefined,
    })
      .then(setSources)
      .catch(() => setSources([]));
  }, [selectedProductId, selectedReleaseId]);

  useEffect(() => {
    if (!selectedTopicId) {
      setSubtopics([]);
      return;
    }
    void listTopicSubtopics(selectedTopicId)
      .then(setSubtopics)
      .catch(() => setSubtopics([]));
  }, [selectedTopicId]);

  return (
    <div className="dashboard-stack">
      <section className="card">
        <div className="card-header">
          <div>
            <h2>SAP Product Catalogue &amp; Release Selection</h2>
            <p className="muted">
              Select an SAP product, release, and topic (e.g., SAP S/4HANA 2023 — FI / MM / PP)
            </p>
          </div>
          <button className="btn" onClick={() => void loadProducts()}>
            Refresh Catalogue
          </button>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        <div className="inline-form">
          <select
            aria-label="SAP Product"
            value={selectedProductId}
            onChange={(e) => setSelectedProductId(e.target.value)}
          >
            {products.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name} ({p.code})
              </option>
            ))}
          </select>

          <select
            aria-label="SAP Release"
            value={selectedReleaseId}
            onChange={(e) => setSelectedReleaseId(e.target.value)}
          >
            {releases.length === 0 && <option value="">No releases registered</option>}
            {releases.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>

          <select
            aria-label="SAP Topic"
            value={selectedTopicId}
            onChange={(e) => setSelectedTopicId(e.target.value)}
          >
            {topics.length === 0 && <option value="">No topics registered</option>}
            {topics.map((t) => (
              <option key={t.id} value={t.id}>
                {t.code} — {t.name}
              </option>
            ))}
          </select>
        </div>

        {subtopics.length > 0 && (
          <div>
            <p className="muted" style={{ marginBottom: "0.5rem" }}>
              <strong>Subtopics:</strong>
            </p>
            <div className="stats-grid">
              {subtopics.map((sub) => (
                <div key={sub.id} className="stat-box">
                  <span className="stat-label">{sub.code}</span>
                  <strong className="stat-value" style={{ fontSize: "0.92rem" }}>
                    {sub.name}
                  </strong>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      <section className="card">
        <h2>SAP Source Registry</h2>
        <p className="muted" style={{ marginBottom: "1rem" }}>
          Official SAP sources, acquisition methods, and robots.txt access status
        </p>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Source Name</th>
                <th>Method</th>
                <th>Access Status</th>
                <th>Robots Policy</th>
                <th>Releases / Topics</th>
                <th>URL</th>
              </tr>
            </thead>
            <tbody>
              {sources.map((src) => (
                <tr key={src.id}>
                  <td>{src.name}</td>
                  <td>{src.acquisition_method}</td>
                  <td>
                    <span
                      className={`status-pill ${
                        src.access_status === "accessible"
                          ? "status-ok"
                          : src.access_status === "restricted_robots"
                          ? "status-degraded"
                          : "status-unhealthy"
                      }`}
                    >
                      {src.access_status}
                    </span>
                  </td>
                  <td>{src.respect_robots_txt ? "Enforced" : "Disabled"}</td>
                  <td>
                    {src.releases.join(", ") || "-"} / {src.topics.join(", ") || "-"}
                  </td>
                  <td className="truncate-cell">{src.base_url || "N/A (Upload/Package)"}</td>
                </tr>
              ))}
              {sources.length === 0 && (
                <tr>
                  <td colSpan={6} className="muted">
                    No registered sources for this product/release selection.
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

