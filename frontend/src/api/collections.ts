import { API_BASE_URL, ApiError, apiGet, apiPost } from "./client";
import type { JobItem } from "./ingestion";

export interface CollectedDocument {
  id: string;
  source_id: string;
  product_id: string | null;
  release_id: string | null;
  topic_id: string | null;
  acquisition_method: string | null;
  title: string;
  document_type: string;
  sap_product_category: string | null;
  extraction_status: string;
  processing_status: string;
  canonical_url: string | null;
  topic_codes: string[];
  user_selected_topics: string[];
  auto_detected_topics: string[];
  human_approved_topics: string[];
  updated_at: string;
}

export interface UploadCollectionResult {
  document: CollectedDocument;
  job_id: string;
  is_duplicate: boolean;
  version_number: number;
}

export function startTopicCollection(payload: {
  product_id: string;
  release_id: string;
  topic_id: string;
  subtopic_ids: string[];
  source_id: string;
}): Promise<JobItem> {
  return apiPost<JobItem>("/api/v1/collections/start", payload);
}

export async function uploadTopicDocument(payload: {
  product_id: string;
  release_id: string;
  topic_id: string;
  subtopic_ids: string[];
  title?: string;
  file: File;
}): Promise<UploadCollectionResult> {
  const form = new FormData();
  form.append("product_id", payload.product_id);
  form.append("release_id", payload.release_id);
  form.append("topic_id", payload.topic_id);
  form.append("subtopic_ids", payload.subtopic_ids.join(","));
  if (payload.title) {
    form.append("title", payload.title);
  }
  form.append("file", payload.file);

  const response = await fetch(`${API_BASE_URL}/api/v1/collections/upload`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    let detail = `Upload failed with status ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // ignore non-JSON error
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as UploadCollectionResult;
}

export function listCollectionJobs(): Promise<JobItem[]> {
  return apiGet<JobItem[]>("/api/v1/collections/jobs?limit=25");
}

export function listCollectedDocuments(params: {
  productId?: string;
  releaseId?: string;
  topicId?: string;
}): Promise<CollectedDocument[]> {
  const qs = new URLSearchParams({ limit: "50" });
  if (params.productId) qs.set("product_id", params.productId);
  if (params.releaseId) qs.set("release_id", params.releaseId);
  if (params.topicId) qs.set("topic_id", params.topicId);
  return apiGet<CollectedDocument[]>(`/api/v1/collections/documents?${qs.toString()}`);
}

