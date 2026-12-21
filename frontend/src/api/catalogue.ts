import { apiGet } from "./client";

export interface SapProduct {
  id: string;
  code: string;
  name: string;
  description: string | null;
  is_active: boolean;
}

export interface SapRelease {
  id: string;
  product_id: string;
  code: string;
  name: string;
  release_year: number | null;
  is_default: boolean;
  is_active: boolean;
}

export interface SapTopic {
  id: string;
  parent_topic_id: string | null;
  product_id: string | null;
  release_id: string | null;
  code: string;
  name: string;
  topic_type: string;
  sort_order: number;
  description: string | null;
  is_active: boolean;
}

export interface RegistrySource {
  id: string;
  name: string;
  base_url: string | null;
  product_id: string | null;
  sap_product_category: string;
  source_type: string;
  acquisition_method: string;
  respect_robots_txt: boolean;
  access_status: string;
  health_status: string;
  is_active: boolean;
  releases: string[];
  topics: string[];
}

export function listSapProducts(): Promise<SapProduct[]> {
  return apiGet<SapProduct[]>("/api/v1/sap/products");
}

export function listProductReleases(productId: string): Promise<SapRelease[]> {
  return apiGet<SapRelease[]>(`/api/v1/sap/products/${productId}/releases`);
}

export function listSapTopics(params: {
  productId?: string;
  releaseId?: string;
  topicType?: string;
}): Promise<SapTopic[]> {
  const qs = new URLSearchParams();
  if (params.productId) qs.set("product_id", params.productId);
  if (params.releaseId) qs.set("release_id", params.releaseId);
  if (params.topicType) qs.set("topic_type", params.topicType);
  return apiGet<SapTopic[]>(`/api/v1/sap/topics?${qs.toString()}`);
}

export function listTopicSubtopics(topicId: string): Promise<SapTopic[]> {
  return apiGet<SapTopic[]>(`/api/v1/sap/topics/${topicId}/subtopics`);
}

export function listRegistrySources(params: {
  productId?: string;
  releaseId?: string;
  topicId?: string;
}): Promise<RegistrySource[]> {
  const qs = new URLSearchParams();
  if (params.productId) qs.set("product_id", params.productId);
  if (params.releaseId) qs.set("release_id", params.releaseId);
  if (params.topicId) qs.set("topic_id", params.topicId);
  return apiGet<RegistrySource[]>(`/api/v1/sap/sources?${qs.toString()}`);
}

