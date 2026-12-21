import { API_BASE_URL, apiGet, apiPost } from "./client";
import type { JobItem } from "./ingestion";

export interface PdfStatistics {
  total_generated_pdfs: number;
  pdfs_generated_today: number;
  active_jobs: number;
  failed_jobs: number;
  total_pdf_bytes: number;
}

export interface PdfTemplateItem {
  id: string;
  code: string;
  name: string;
  description: string | null;
  version: string;
  accent_color: string;
  is_system: boolean;
  is_active: boolean;
}

export interface GeneratedPdfItem {
  id: string;
  document_version_id: string | null;
  template_id: string | null;
  template_version: string | null;
  sap_product_category: string | null;
  title: string;
  storage_key: string;
  file_name: string;
  byte_size: number;
  content_hash: string;
  generation_number: number;
  is_latest: boolean;
  created_at: string;
}

export interface DocumentVersionOption {
  id: string;
  version_number: number;
  created_at: string;
}

export function fetchPdfStatistics(): Promise<PdfStatistics> {
  return apiGet<PdfStatistics>("/api/v1/pdf/statistics");
}

export function listPdfTemplates(): Promise<PdfTemplateItem[]> {
  return apiGet<PdfTemplateItem[]>("/api/v1/pdf/templates");
}

export function listGeneratedPdfs(): Promise<GeneratedPdfItem[]> {
  return apiGet<GeneratedPdfItem[]>("/api/v1/pdf/documents?limit=50");
}

export function listPdfJobs(): Promise<JobItem[]> {
  return apiGet<JobItem[]>("/api/v1/pdf/jobs?limit=25");
}

export function listDocumentVersionOptions(documentId: string): Promise<DocumentVersionOption[]> {
  return apiGet<DocumentVersionOption[]>(`/api/v1/documents/${documentId}/versions`);
}

export function generatePdf(payload: {
  document_id: string;
  document_version_id?: string;
  template_id?: string;
}): Promise<JobItem> {
  return apiPost<JobItem>("/api/v1/pdf/generate", payload);
}

export function retryPdfJob(jobId: string): Promise<JobItem> {
  return apiPost<JobItem>(`/api/v1/pdf/jobs/${jobId}/retry`);
}

export function cancelPdfJob(jobId: string): Promise<JobItem> {
  return apiPost<JobItem>(`/api/v1/pdf/jobs/${jobId}/cancel`);
}

export function getGeneratedPdfDownloadUrl(artifactId: string): string {
  return `${API_BASE_URL}/api/v1/pdf/documents/${artifactId}/download`;
}

