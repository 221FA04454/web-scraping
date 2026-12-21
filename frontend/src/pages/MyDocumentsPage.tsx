import { useCallback, useEffect, useMemo, useState } from "react";
import { listSapProducts, type SapProduct } from "../api/catalogue";
import {
  listClassificationDocuments,
  type ClassificationDocSummary,
} from "../api/classification";
import { getDocumentDownloadUrl, listDocuments, type DocumentItem } from "../api/ingestion";

interface MyDocumentsPageProps {
  onOpenDocument: (documentId: string) => void;
}

function friendlyApprovalBadge(status: string): { label: string; cls: string } {
  if (status === "approved") return { label: "Approved", cls: "status-ok" };
  if (status === "rejected") return { label: "Rejected", cls: "status-unhealthy" };
  return { label: "Awaiting Review", cls: "status-degraded" };
}

export function MyDocumentsPage({ onOpenDocument }: MyDocumentsPageProps) {
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [clsMap, setClsMap] = useState<Record<string, ClassificationDocSummary>>({});
  const [products, setProducts] = useState<SapProduct[]>([]);

  const [search, setSearch] = useState("");
  const [filterProduct, setFilterProduct] = useState("");
  const [filterType, setFilterType] = useState("");
  const [filterStatus, setFilterStatus] = useState("");
  const [sortOrder, setSortOrder] = useState<"newest" | "oldest">("newest");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [docList, clsList, prodList] = await Promise.all([
        listDocuments({}),
        listClassificationDocuments(),
        listSapProducts(),
      ]);
      setDocs(docList);
      const map: Record<string, ClassificationDocSummary> = {};
      for (const c of clsList) map[c.document_id] = c;
      setClsMap(map);
      setProducts(prodList);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load documents");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = docs.filter((d) => {
      const cls = clsMap[d.id];
      if (q && !d.title.toLowerCase().includes(q) && !(d.canonical_url || "").toLowerCase().includes(q)) {
        return false;
      }
      if (filterProduct && d.sap_product_category !== filterProduct) return false;
      if (filterType && d.document_type !== filterType) return false;
      if (filterStatus) {
        const rev = cls?.review_status ?? "pending";
        if (filterStatus !== rev && filterStatus !== d.extraction_status) return false;
      }
      return true;
    });

    list.sort((a, b) => {
      const ta = new Date(a.updated_at).getTime();
      const tb = new Date(b.updated_at).getTime();
      return sortOrder === "newest" ? tb - ta : ta - tb;
    });
    return list;
  }, [docs, clsMap, search, filterProduct, filterType, filterStatus, sortOrder]);

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h2 className="page-title">My Documents</h2>
          <p className="page-subtitle">
            Browse, search, inspect, and review collected SAP documentation
          </p>
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => void load()}>
          Refresh Library
        </button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <section className="card">
        <div className="inline-form">
          <input
            type="text"
            placeholder="Search by document name..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ minWidth: "220px" }}
          />
          <select value={filterProduct} onChange={(e) => setFilterProduct(e.target.value)}>
            <option value="">All Products</option>
            {products.map((p) => (
              <option key={p.id} value={p.code}>
                {p.name}
              </option>
            ))}
          </select>
          <select value={filterType} onChange={(e) => setFilterType(e.target.value)}>
            <option value="">All Formats</option>
            <option value="pdf">PDF</option>
            <option value="html">HTML</option>
            <option value="xml">XML</option>
            <option value="text">TXT</option>
          </select>
          <select value={filterStatus} onChange={(e) => setFilterStatus(e.target.value)}>
            <option value="">All Statuses</option>
            <option value="pending">Awaiting Review</option>
            <option value="approved">Approved</option>
            <option value="rejected">Rejected</option>
            <option value="completed">Extracted</option>
            <option value="failed">Extraction Failed</option>
          </select>
          <select
            value={sortOrder}
            onChange={(e) => setSortOrder(e.target.value as "newest" | "oldest")}
          >
            <option value="newest">Newest First</option>
            <option value="oldest">Oldest First</option>
          </select>
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Document Title</th>
                <th>Product / Format</th>
                <th>Approved Topics</th>
                <th>Review Status</th>
                <th>Last Updated</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((doc) => {
                const cls = clsMap[doc.id];
                const badge = friendlyApprovalBadge(cls?.review_status ?? "pending");
                return (
                  <tr key={doc.id}>
                    <td className="truncate-cell">
                      <strong>{doc.title}</strong>
                      <div className="muted" style={{ fontSize: "0.76rem" }}>
                        {doc.canonical_url ? "Web Source" : "Uploaded File"}
                      </div>
                    </td>
                    <td>
                      {(doc.sap_product_category || "-").toUpperCase()} / {doc.document_type.toUpperCase()}
                    </td>
                    <td style={{ fontSize: "0.82rem" }}>
                      {cls?.human_approved_topics.map((t) => t.topic_name).join(", ") || "Not yet approved"}
                    </td>
                    <td>
                      <span className={`status-pill ${badge.cls}`}>{badge.label}</span>
                    </td>
                    <td style={{ fontSize: "0.8rem" }}>
                      {new Date(doc.updated_at).toLocaleDateString()}
                    </td>
                    <td className="actions-cell">
                      <button
                        type="button"
                        className="btn-sm"
                        onClick={() => onOpenDocument(doc.id)}
                      >
                        View Details
                      </button>
                      <a
                        href={getDocumentDownloadUrl(doc.id)}
                        target="_blank"
                        rel="noreferrer"
                        className="btn-sm"
                      >
                        Download Original
                      </a>
                      {doc.canonical_url && (
                        <a
                          href={doc.canonical_url}
                          target="_blank"
                          rel="noreferrer"
                          className="btn-sm"
                        >
                          View Source
                        </a>
                      )}
                    </td>
                  </tr>
                );
              })}
              {filtered.length === 0 && (
                <tr>
                  <td colSpan={6} className="muted">
                    No documents match your current filters.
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

