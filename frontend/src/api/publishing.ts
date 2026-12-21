import { API_BASE_URL, apiGet, apiPost } from "./client";
import type { JobItem } from "./ingestion";

export interface EligibleDocPreview {
  document_id: string;
  title: string;
  document_type: string;
  version_number: number;
  acquisition_method: string | null;
  topic_code: string;
}

export interface ExcludedDocPreview {
  document_id: string;
  title: string;
  reason: string;
}

export interface TopicEligibilityPreview {
  topic_id: string;
  topic_code: string;
  topic_name: string;
  eligible_count: number;
  excluded_count: number;
  status: "ready" | "no_approved_documents";
  eligible_documents: EligibleDocPreview[];
  excluded_documents: ExcludedDocPreview[];
}

export interface TopicPdfArtifact {
  id: string;
  artifact_type: string;
  product_id: string | null;
  release_id: string | null;
  topic_id: string | null;
  title: string;
  file_name: string;
  byte_size: number;
  generation_number: number;
  is_latest: boolean;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export function previewEligibleDocuments(params: {
  productId: string;
  releaseId: string;
  topicId: string;
  subtopicIds: string[];
}): Promise<TopicEligibilityPreview[]> {
  const qs = new URLSearchParams({
    product_id: params.productId,
    release_id: params.releaseId,
    topic_id: params.topicId,
  });
  if (params.subtopicIds.length > 0) {
    qs.set("subtopic_ids", params.subtopicIds.join(","));
  }
  return apiGet<TopicEligibilityPreview[]>(`/api/v1/publishing/preview?${qs.toString()}`);
}

export function startTopicPdfPublishing(payload: {
  product_id: string;
  release_id: string;
  topic_id: string;
  subtopic_ids: string[];
  output_mode: "subtopic" | "master" | "bulk";
  include_master: boolean;
  template_id?: string;
}): Promise<JobItem> {
  return apiPost<JobItem>("/api/v1/publishing/generate", payload);
}

export function listPublishingJobs(): Promise<JobItem[]> {
  return apiGet<JobItem[]>("/api/v1/publishing/jobs?limit=25");
}

export function listPublishedArtifacts(params?: {
  productId?: string;
  releaseId?: string;
  topicId?: string;
}): Promise<TopicPdfArtifact[]> {
  const qs = new URLSearchParams({ limit: "50" });
  if (params?.productId) qs.set("product_id", params.productId);
  if (params?.releaseId) qs.set("release_id", params.releaseId);
  if (params?.topicId) qs.set("topic_id", params.topicId);
  return apiGet<TopicPdfArtifact[]>(`/api/v1/publishing/artifacts?${qs.toString()}`);
}

export function getPublishedArtifactDownloadUrl(artifactId: string): string {
  return `${API_BASE_URL}/api/v1/publishing/artifacts/${artifactId}/download`;
}

export interface PublishedArchive {
  id: string;
  product_id: string;
  release_id: string;
  publishing_job_id: string | null;
  title: string;
  file_name: string;
  status: string;
  included_count: number;
  failed_count: number;
  byte_size: number;
  content_hash: string;
  error_message: string | null;
  created_at: string;
}

export function createZipArchive(payload: {
  product_id: string;
  release_id: string;
  publishing_job_id?: string;
  artifact_ids?: string[];
  topic_ids?: string[];
  entire_release?: boolean;
}): Promise<PublishedArchive> {
  return apiPost<PublishedArchive>("/api/v1/publishing/archives", payload);
}

export function listZipArchives(params?: {
  productId?: string;
  releaseId?: string;
}): Promise<PublishedArchive[]> {
  const qs = new URLSearchParams({ limit: "25" });
  if (params?.productId) qs.set("product_id", params.productId);
  if (params?.releaseId) qs.set("release_id", params.releaseId);
  return apiGet<PublishedArchive[]>(`/api/v1/publishing/archives?${qs.toString()}`);
}

export function getZipArchiveDownloadUrl(archiveId: string): string {
  return `${API_BASE_URL}/api/v1/publishing/archives/${archiveId}/download`;
}

