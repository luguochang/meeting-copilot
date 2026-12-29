export type JsonRecord = Record<string, unknown>;

export class ContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ContractError";
  }
}

export function record(value: unknown, field = "response"): JsonRecord {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new ContractError(`${field} must be an object`);
  }
  return value as JsonRecord;
}

export function optionalRecord(value: unknown): JsonRecord | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonRecord)
    : null;
}

export function requiredString(value: unknown, field: string): string {
  if (typeof value !== "string" || !value.trim()) throw new ContractError(`${field} must be a non-empty string`);
  return value.trim();
}

export function optionalString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

export function requiredNumber(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new ContractError(`${field} must be a number`);
  return value;
}

export function optionalNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function nullableString(value: unknown, field: string): string | null {
  if (value === null) return null;
  if (typeof value !== "string" || !value.trim()) {
    throw new ContractError(`${field} must be null or a non-empty string`);
  }
  return value.trim();
}

export function nullableConfidence(value: unknown, field: string): number | null {
  if (value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1) {
    throw new ContractError(`${field} must be null or a number between 0 and 1`);
  }
  return value;
}

export function nonNegativeInteger(value: unknown, field: string, fallback = 0): number {
  if (value === undefined || value === null) return fallback;
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new ContractError(`${field} must be a non-negative integer`);
  }
  return value;
}

export function optionalBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

export function boundedProgress(value: unknown): number | null {
  const parsed = optionalNumber(value);
  if (parsed === null) return null;
  return Math.min(100, Math.max(0, parsed <= 1 ? parsed * 100 : parsed));
}

export function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && Boolean(item.trim())) : [];
}

export function first(source: JsonRecord, ...keys: string[]): unknown {
  for (const key of keys) if (key in source) return source[key];
  return undefined;
}
