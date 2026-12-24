import { useConsoleStore } from "./store";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function detailOf(response: Response): Promise<string> {
  const fallback = `HTTP ${response.status}`;
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && "detail" in body) {
      const detail = (body as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (detail && typeof detail === "object" && "message" in detail) {
        const message = (detail as { message: unknown }).message;
        if (typeof message === "string" && message.trim()) return message;
      }
    }
  } catch {
    return fallback;
  }
  return fallback;
}

// A reverse proxy may serve a separate control plane under a path prefix.
export function controlPath(path: string, project = new URLSearchParams(location.search).get("project")): string {
  if (project && /^\/internal\/agent\//.test(path)) {
    if (!/^[a-z][a-z0-9_-]{0,47}$/.test(project)) throw new Error("项目标识无效");
    path = path.replace("/internal/agent/", `/internal/projects/${project}/agent/`);
  }
  return import.meta.env.BASE_URL.replace(/\/console\/$/, "") + path;
}

export async function request<T>(path: string, init: RequestInit = {}, project?: string): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(controlPath(path, project), {
      ...init,
      headers,
      cache: "no-store",
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, "网络错误：无法连接控制面");
  }

  if (response.status === 401) {
    useConsoleStore().clearConnection();
    throw new ApiError(401, "会话已失效，请重新登录");
  }

  if (!response.ok) {
    throw new ApiError(response.status, await detailOf(response));
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export interface SessionUser {
  name: string;
  email: string;
  role?: string | null;
}

export interface ProjectInfo { id: string; title: string; default: boolean }

export interface SessionInfo {
  projects?: ProjectInfo[];
  project_hub?: boolean;
  provider: string;
  login_url: string;
  user?: SessionUser;
  permissions?: string[];
}

export async function probeSession(): Promise<SessionInfo> {
  return request<SessionInfo>("/api/session");
}

export async function logoutRequest(): Promise<{ ok: boolean; logout_url?: string }> {
  return request<{ ok: boolean; logout_url?: string }>("/api/session/logout", {
    method: "POST",
  });
}

export function isNotFound(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

export function errorText(err: unknown, fallback = "请求失败"): string {
  return err instanceof Error && err.message ? err.message : fallback;
}
