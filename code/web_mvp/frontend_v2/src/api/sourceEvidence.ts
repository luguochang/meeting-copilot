import type { AskAiEvidence, DocumentSourceEvidence, TranscriptSourceEvidence } from "../domain/events";
import { ContractError } from "./schemas/common";

export function isTranscriptEvidence(value: AskAiEvidence): value is TranscriptSourceEvidence {
  return value.sourceType === undefined || value.sourceType === "transcript";
}

export function parseDocumentSourceEvidence(raw: unknown): DocumentSourceEvidence {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new ContractError("资料引用必须是对象");
  const item = raw as Record<string, unknown>;
  const pick = (snake: string, camel: string) => snake in item ? item[snake] : item[camel];
  const text = (snake: string, camel: string) => {
    const value = pick(snake, camel);
    if (typeof value !== "string" || !value.trim()) throw new ContractError(`资料引用 ${snake} 缺失`);
    return value;
  };
  const integer = (snake: string, camel: string, minimum: number) => {
    const value = pick(snake, camel);
    if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) throw new ContractError(`资料引用 ${snake} 无效`);
    return value;
  };
  const type = pick("source_type", "sourceType");
  if (type !== "document" && type !== "project_state" && type !== "meeting_attachment") throw new ContractError("来源不是资料引用");
  const locator = item.locator;
  if (!locator || typeof locator !== "object" || Array.isArray(locator)) throw new ContractError("资料引用缺少原文位置");
  const common = {
    sourceId: text("source_id", "sourceId"), title: text("title", "title"),
    versionId: text("version_id", "versionId"), version: integer("version", "version", 1),
    contentHash: text("content_hash", "contentHash"), locator: locator as Record<string, unknown>,
    quote: text("quote", "quote"), contextRevision: integer("context_revision", "contextRevision", 0),
  };
  if (type === "meeting_attachment") return {
    ...common, sourceType: type, setId: text("set_id", "setId"), meetingId: text("meeting_id", "meetingId"),
    attachmentId: text("attachment_id", "attachmentId"),
    ...(item.ordinal !== undefined ? { ordinal: integer("ordinal", "ordinal", 0) } : {}),
  };
  const meeting = pick("source_meeting_id", "sourceMeetingId");
  const project = {
    ...common, projectId: text("project_id", "projectId"),
    ...(meeting !== undefined ? { sourceMeetingId: meeting === null ? null : text("source_meeting_id", "sourceMeetingId") } : {}),
  };
  const retrievalMode = pick("retrieval_mode", "retrievalMode");
  if (type === "project_state") {
    if (retrievalMode != null && retrievalMode !== "project_state") throw new ContractError("项目状态引用模式无效");
    return {
      ...project, sourceType: type, retrievalMode: "project_state",
      documentId: pick("document_id", "documentId") == null ? null : text("document_id", "documentId"),
    };
  }
  const summarySource = pick("summary_source", "summarySource");
  if (retrievalMode != null && retrievalMode !== "fts5_span" && retrievalMode !== "document_summary") throw new ContractError("资料引用模式无效");
  if (summarySource != null && summarySource !== "extractive" && summarySource !== "llm") throw new ContractError("资料摘要来源无效");
  return {
    ...project, sourceType: type, documentId: text("document_id", "documentId"),
    ...(retrievalMode ? { retrievalMode } : {}), ...(summarySource ? { summarySource } : {}),
  };
}

export function parseDocumentSources(value: unknown): DocumentSourceEvidence[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > 20) throw new ContractError("资料引用列表无效");
  return value.map(parseDocumentSourceEvidence);
}

export function serializeDocumentSource(item: DocumentSourceEvidence): Record<string, unknown> {
  const common = {
    source_type: item.sourceType, source_id: item.sourceId, title: item.title, version_id: item.versionId,
    version: item.version, content_hash: item.contentHash, locator: item.locator,
    quote: item.quote, context_revision: item.contextRevision,
  };
  if (item.sourceType === "meeting_attachment") {
    return { ...common, set_id: item.setId, meeting_id: item.meetingId, attachment_id: item.attachmentId };
  }
  return {
    ...common, document_id: item.documentId, project_id: item.projectId,
    ...(item.sourceMeetingId !== undefined ? { source_meeting_id: item.sourceMeetingId } : {}),
    ...(item.retrievalMode ? { retrieval_mode: item.retrievalMode } : {}),
    ...(item.sourceType === "document" && item.summarySource ? { summary_source: item.summarySource } : {}),
  };
}
