import { isFormalLlmFirstPayload, type MeetingFact } from "../events";

export function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function stringValue(record: Record<string, unknown>, ...keys: string[]): string | null {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return null;
}

export function numberValue(record: Record<string, unknown>, ...keys: string[]): number | null {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "number" && Number.isFinite(value)) return value;
  }
  return null;
}

export function formalAiFromPayload(value: Record<string, unknown>): MeetingFact["formalAi"] {
  if (!isFormalLlmFirstPayload(value)) return null;
  const evidence = value.evidence as Record<string, unknown>;
  return {
    source: "llm_first",
    jobId: value.job_id as string,
    batchId: value.batch_id as string,
    provider: value.provider as string,
    model: value.model as string,
    llmCalled: true,
    evidence: {
      segmentIds: (evidence.segment_ids as unknown[]).filter((item): item is string => typeof item === "string"),
      quote: typeof evidence.quote === "string" ? evidence.quote : "",
      evidenceHash: typeof evidence.evidence_hash === "string" ? evidence.evidence_hash : null,
      stateRevision: typeof evidence.state_revision === "number" ? evidence.state_revision : null,
    },
  };
}

export function normalizedHistoryText(...values: Array<string | null | undefined>): string {
  return values.map((value) => value?.trim().replace(/\s+/g, " ").toLocaleLowerCase() ?? "").join("|");
}

export function booleanValue(record: Record<string, unknown>, ...keys: string[]): boolean | null {
  for (const key of keys) {
    if (typeof record[key] === "boolean") return record[key];
  }
  return null;
}

export function stringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string" && Boolean(item.trim()))
    : [];
}
