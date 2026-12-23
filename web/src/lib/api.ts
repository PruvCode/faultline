import { keepPreviousData, QueryClient, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import type {
  AgentInfo, Dataset, DatasetRow, Diagnosis, DivergenceReport, ExperimentReport, ExperimentRow, Graph, Health, Overview,
  ReplayMode, ReplayRun, ReportRow, Settings, SpanPage, StoredReport, TraceDetail, TracePage, TraceRow,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly hint: string | null;
  constructor(status: number, code: string, message: string, hint: string | null) {
    super(message);
    this.status = status;
    this.code = code;
    this.hint = hint;
  }
}

const PROJECT_KEY = "faultline.project";

export function currentProject(): string | null {
  try {
    return localStorage.getItem(PROJECT_KEY);
  } catch {
    return null;
  }
}

export function setProject(name: string): void {
  localStorage.setItem(PROJECT_KEY, name);
  // Everything on screen belongs to the previous project, including the ids in the URL.
  window.location.assign("/");
}

function errorFrom(status: number, body: unknown): ApiError {
  const e = (body as { error?: { code?: unknown; message?: unknown; hint?: unknown } } | null)?.error;
  return new ApiError(
    status,
    typeof e?.code === "string" ? e.code : "http_error",
    typeof e?.message === "string" ? e.message : `The server answered with status ${status}.`,
    typeof e?.hint === "string" && e.hint ? e.hint : null,
  );
}

export async function request<T>(path: string, init?: { method: string; body?: unknown; signal?: AbortSignal }): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const project = currentProject();
  if (project) headers["X-Faultline-Project"] = project;
  if (init && init.method !== "GET") {
    headers["Content-Type"] = "application/json";
    headers["X-Faultline-Client"] = "1";
  }
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method: init?.method ?? "GET",
      headers,
      body: init?.body === undefined ? undefined : JSON.stringify(init.body),
      signal: init?.signal,
    });
  } catch (cause) {
    if (init?.signal?.aborted) throw cause;
    throw new ApiError(0, "unreachable", "Cannot reach the FAULTLINE server.", "Check that `faultline serve` is still running.");
  }
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) throw errorFrom(res.status, body);
  return body as T;
}

type Params = Record<string, string | number | null | undefined>;
export function qs(params: Params): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      refetchOnWindowFocus: true,
      // 4xx answers will not change by asking again.
      retry: (n, err) => n < 1 && !(err instanceof ApiError && err.status >= 400 && err.status < 500),
      retryDelay: 400,
    },
  },
});

const e = encodeURIComponent;
const get = <T,>(path: string) => ({ signal }: { signal: AbortSignal }) => request<T>(path, { method: "GET", signal });

export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: get<Health>("/health") });
export const useProjects = () => useQuery({ queryKey: ["projects"], queryFn: get<string[]>("/projects") });
export const useOverview = (days: number) =>
  useQuery({ queryKey: ["overview", days], queryFn: get<Overview>(`/overview?days=${days}`), placeholderData: keepPreviousData });

export interface TraceFilters {
  search?: string; status?: string; outcome?: string; tool?: string; model?: string; experiment_id?: string; since?: string;
}
export const useTraces = (filters: TraceFilters, limit = 50) =>
  useInfiniteQuery({
    queryKey: ["traces", filters, limit],
    queryFn: ({ pageParam, signal }) =>
      request<TracePage>(`/traces${qs({ ...filters, limit, cursor: pageParam })}`, { method: "GET", signal }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.pages.some((p) => p.items.some((t) => t.status === "running")) ? 3000 : false),
  });
export const useFacets = () =>
  useQuery({ queryKey: ["facets"], queryFn: get<{ tools: string[]; models: string[]; names: string[] }>("/facets") });
export const useTrace = (id: string | undefined) =>
  useQuery({
    queryKey: ["trace", id],
    queryFn: get<TraceDetail>(`/traces/${e(id ?? "")}`),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data?.trace.status === "running" ? 2000 : false),
  });
export const SPAN_PAGE = 2000;
export const useSpans = (id: string, live: boolean) =>
  useInfiniteQuery({
    queryKey: ["spans", id],
    queryFn: ({ pageParam, signal }) =>
      request<SpanPage>(`/traces/${e(id)}/spans?offset=${pageParam}&limit=${SPAN_PAGE}`, { method: "GET", signal }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0);
      return last.items.length > 0 && loaded < last.total ? loaded : undefined;
    },
    refetchInterval: live ? 2000 : false,
  });
export const useGraph = (id: string) =>
  useQuery({ queryKey: ["graph", id], queryFn: get<Graph>(`/traces/${e(id)}/graph`) });
export const useDiagnosis = (id: string) =>
  useQuery({ queryKey: ["diagnosis", id], queryFn: get<Diagnosis>(`/traces/${e(id)}/diagnosis`) });

export const compare = (baseline: string, candidate: string, save: boolean, signal?: AbortSignal) =>
  request<DivergenceReport>("/compare", { method: "POST", body: { baseline, candidate, save }, signal });
export const useCompare = (baseline: string, candidate: string) =>
  useQuery({
    queryKey: ["compare", baseline, candidate],
    queryFn: ({ signal }) => compare(baseline, candidate, false, signal),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
export const useReports = (kind: ReportRow["kind"], limit = 100) =>
  useQuery({ queryKey: ["reports", kind, limit], queryFn: get<ReportRow[]>(`/reports?kind=${kind}&limit=${limit}`) });
export const useReport = (id: string | null | undefined) =>
  useQuery({
    queryKey: ["report", id],
    queryFn: get<StoredReport>(`/reports/${e(id ?? "")}`),
    enabled: !!id,
    staleTime: Infinity,
  });
export const useAgents = () => useQuery({ queryKey: ["agents"], queryFn: get<AgentInfo[]>("/agents") });
export interface ReplayRequest {
  trace: string; mode: ReplayMode; agent?: string; changes?: Record<string, unknown>; tool_overrides?: Record<string, unknown>;
}
export const replay = (body: ReplayRequest) =>
  request<{ run: ReplayRun; report: DivergenceReport | null }>("/replays", { method: "POST", body });
export const useReplays = (limit = 20) =>
  useQuery({
    queryKey: ["replays", limit],
    queryFn: get<{ id: string; created_at: number | string; run: ReplayRun }[]>(`/replays?limit=${limit}`),
  });
export const useDatasets = () => useQuery({ queryKey: ["datasets"], queryFn: get<DatasetRow[]>("/datasets") });
export const useDataset = (name: string | null) =>
  useQuery({ queryKey: ["dataset", name], queryFn: get<Dataset>(`/datasets/${e(name ?? "")}`), enabled: !!name });
export const useExperiments = () => useQuery({ queryKey: ["experiments"], queryFn: get<ExperimentRow[]>("/experiments") });
export const useExperiment = (id: string) =>
  useQuery({
    queryKey: ["experiment", id],
    queryFn: get<ExperimentReport>(`/experiments/${e(id)}`),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 3000 : false),
  });
export const useSettings = () => useQuery({ queryKey: ["settings"], queryFn: get<Settings>("/settings") });
export const prune = (body: { older_than_days?: number; keep_last?: number; dry_run: boolean }) =>
  request<{ deleted: number }>("/maintenance/prune", { method: "POST", body });
export const labelTrace = (id: string, label: string) =>
  request<TraceRow>(`/traces/${e(id)}/label`, { method: "POST", body: { label } });
export const deleteTrace = (id: string) => request<{ deleted: boolean }>(`/traces/${e(id)}`, { method: "DELETE" });
