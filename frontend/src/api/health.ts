import { apiGet } from "./client";

export interface DependencyStatus {
  healthy: boolean;
  detail: string;
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
  dependencies: Record<string, DependencyStatus>;
}

export function fetchHealthOverview(signal?: AbortSignal): Promise<HealthResponse> {
  return apiGet<HealthResponse>("/health", signal);
}

