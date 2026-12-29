import { ContractError } from "../schema";

export function apiRecord(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ContractError(`${label} must be an object`);
  }
  return value as Record<string, unknown>;
}

export function apiString(value: unknown, label: string): string {
  if (typeof value !== "string" || !value.trim()) throw new ContractError(`${label} must be a string`);
  return value;
}

export class ApiError extends Error {
  readonly status: number;
  readonly body: unknown;

  constructor(status: number, message: string, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

export function trimBaseUrl(value: string): string {
  return value.trim().replace(/\/+$/, "");
}

export function endpoint(baseUrl: string, path: string): string {
  return `${baseUrl}${path}`;
}

export async function responseBody(response: Response): Promise<unknown> {
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) return response.json();
  const text = await response.text();
  return text || null;
}

export function errorMessage(status: number, body: unknown): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object" && "message" in detail) {
      const message = (detail as { message?: unknown }).message;
      if (typeof message === "string") return message;
    }
  }
  return `请求失败（${status}）`;
}

export interface HttpTransport {
  readonly baseUrl: string;
  request(path: string, init?: RequestInit): Promise<unknown>;
}
