import { API_BASE_URL, apiDelete, apiGet, apiPost, apiPut } from "./client";

export const SAP_PRODUCT_CATEGORIES = [
  { value: "s4hana", label: "SAP S/4HANA" },
  { value: "brim", label: "SAP BRIM" },
  { value: "ecc", label: "SAP ECC" },
  { value: "abap", label: "SAP ABAP" },
  { value: "fiori", label: "SAP Fiori" },
  { value: "btp", label: "SAP BTP" },
  { value: "basis", label: "SAP Basis" },
  { value: "hana", label: "SAP HANA" },
  { value: "bw4hana", label: "SAP BW/4HANA" },
  { value: "pi_po", label: "SAP PI/PO" },
  { value: "integration_suite", label: "SAP Integration Suite" },
  { value: "successfactors", label: "SAP SuccessFactors" },
  { value: "ariba", label: "SAP Ariba" },
  { value: "analytics_cloud", label: "SAP Analytics Cloud" },
  { value: "datasphere", label: "SAP Datasphere" },
  { value: "security", label: "SAP Security" },
  { value: "cloud_alm", label: "SAP Cloud ALM" },
  { value: "solution_manager", label: "SAP Solution Manager" },
  { value: "other", label: "Other" },
] as const;

export interface IngestionStatistics {
  total_sources: number;
  active_sources: number;
  total_discovered_urls: number;
  total_documents: number;
  processed_documents: number;
  failed_documents: number;
  duplicate_events: number;
  queued_jobs: number;
  running_jobs: number;
  failed_jobs: number;
  completed_jobs: number;
  total_storage_bytes: number;
}

export interface SourceItem {
  id: string;
  name: string;
  source_type: string;
  sap_product_category: string;
  base_url: string | null;
  description: string | null;
  is_active: boolean;
  respect_robots_txt: boolean;
  max_depth: number;
  max_pages: number;
  health_status: string;
  last_crawled_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface JobItem {
  id: string;
  job_type: string;
  status: string;
  current_stage: string;
  outcome: string | null;
  attempt_count: number;
  error_message: string | null;
  payload_json: Record<string, unknown>;
  created_at: string;
  completed_at: string | null;
}

export interface DocumentItem {
  id: string;
  source_id: string;
  canonical_url: string | null;
  title: string;
  document_type: string;
  sap_product_category: string | null;
  language: string | null;
  extraction_status: string;
  processing_status: string;
  last_error: string | null;
  updated_at: string;
}

export function fetchIngestionStatistics(): Promise<IngestionStatistics> {
  return apiGet<IngestionStatistics>("/api/v1/ingestion/statistics");
}

export function listSources(): Promise<SourceItem[]> {
  return apiGet<SourceItem[]>("/api/v1/sources?limit=50");
}

export function createSource(payload: {
  name: string;
  sap_product_category: string;
  base_url: string;
  max_depth: number;
  max_pages: number;
}): Promise<SourceItem> {
  return apiPost<SourceItem>("/api/v1/sources", payload);
}

export function toggleSourceActive(id: string, isActive: boolean): Promise<SourceItem> {
  return apiPut<SourceItem>(`/api/v1/sources/${id}`, { is_active: isActive });
}

export function deleteSource(id: string): Promise<void> {
  return apiDelete(`/api/v1/sources/${id}`);
}

export function startDiscovery(sourceId: string, autoIngest = false): Promise<JobItem> {
  return apiPost<JobItem>("/api/v1/discovery/start", {
    source_id: sourceId,
    auto_ingest: autoIngest,
  });
}

export function startIngestion(sourceId: string): Promise<JobItem[]> {
  return apiPost<JobItem[]>("/api/v1/ingestion/start", {
    source_id: sourceId,
    ingest_pending: true,
  });
}

export function listIngestionJobs(): Promise<JobItem[]> {
  return apiGet<JobItem[]>("/api/v1/ingestion/jobs?limit=25");
}

export function retryJob(jobId: string): Promise<JobItem> {
  return apiPost<JobItem>(`/api/v1/ingestion/jobs/${jobId}/retry`);
}

export function cancelJob(jobId: string): Promise<JobItem> {
  return apiPost<JobItem>(`/api/v1/ingestion/jobs/${jobId}/cancel`);
}

export function listDocuments(params: {
  sap_product_category?: string;
  document_type?: string;
  search?: string;
}): Promise<DocumentItem[]> {
  const qs = new URLSearchParams({ limit: "50" });
  if (params.sap_product_category) qs.set("sap_product_category", params.sap_product_category);
  if (params.document_type) qs.set("document_type", params.document_type);
  if (params.search) qs.set("search", params.search);
  return apiGet<DocumentItem[]>(`/api/v1/documents?${qs.toString()}`);
}

export function getDocumentDownloadUrl(documentId: string): string {
  return `${API_BASE_URL}/api/v1/documents/${documentId}/download`;
}

