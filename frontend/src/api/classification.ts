import { apiGet, apiPost } from "./client";
import type { JobItem } from "./ingestion";

export interface ClassificationStatistics {
  awaiting_analysis: number;
  analysis_completed: number;
  awaiting_manual_review: number;
  approved_mappings: number;
  duplicate_documents: number;
  version_conflicts: number;
}

export interface TopicMappingSummary {
  topic_id: string;
  topic_code: string;
  topic_name: string;
  mapping_source: string;
  confidence_score: number | null;
  review_status: string;
  is_verified: boolean;
  evidence_json: Record<string, unknown>;
}

export interface ClassificationDocSummary {
  document_id: string;
  title: string;
  document_type: string;
  sap_product_category: string | null;
  analysis_status: string;
  classification_method: string | null;
  detected_module: string | null;
  detected_release: string | null;
  document_category: string | null;
  overall_confidence: number | null;
  review_status: string;
  version_conflict_status: string;
  version_conflict_details: string | null;
  current_version_number: number | null;
  user_selected_topics: TopicMappingSummary[];
  auto_detected_topics: TopicMappingSummary[];
  human_approved_topics: TopicMappingSummary[];
}

export interface ClassificationDocDetail extends ClassificationDocSummary {
  extracted_text_preview: string;
  classification_history: Array<{
    id: string;
    classification_method: string;
    confidence_score: number | null;
    is_active: boolean;
    notes: string | null;
    created_at: string;
  }>;
}

export function fetchClassificationStatistics(): Promise<ClassificationStatistics> {
  return apiGet<ClassificationStatistics>("/api/v1/classification/statistics");
}

export function listClassificationDocuments(): Promise<ClassificationDocSummary[]> {
  return apiGet<ClassificationDocSummary[]>("/api/v1/classification/documents?limit=50");
}

export function getClassificationDocDetail(docId: string): Promise<ClassificationDocDetail> {
  return apiGet<ClassificationDocDetail>(`/api/v1/classification/documents/${docId}`);
}

export function analyzeDocument(docId: string): Promise<JobItem> {
  return apiPost<JobItem>(`/api/v1/classification/analyze/${docId}`);
}

export function analyzePendingBatch(): Promise<JobItem[]> {
  return apiPost<JobItem[]>("/api/v1/classification/analyze/batch");
}

export function submitClassificationReview(
  docId: string,
  payload: {
    decision: "approved" | "rejected" | "changes_requested";
    reviewer_name: string;
    approved_topic_ids?: string[];
    comments?: string;
  }
): Promise<unknown> {
  return apiPost(`/api/v1/classification/documents/${docId}/review`, payload);
}

