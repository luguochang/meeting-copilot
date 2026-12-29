import type { OpenQuestionProjection } from "../../domain/events";

interface MinutesActionItem {
  item: string;
  owner: string | null;
  deadline: string | null;
}

export interface MinutesActions {
  decisions: string[];
  actionItems: MinutesActionItem[];
  risks: string[];
  openQuestions: string[];
}

function strings(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  return value
    .filter((item): item is string => typeof item === "string")
    .map((item) => item.trim())
    .filter((item) => {
      const key = normalizedTextKey(item);
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

function actionItems(value: unknown): MinutesActionItem[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  return value.flatMap((entry) => {
    let parsed: MinutesActionItem | null = null;
    if (typeof entry === "string" && entry.trim()) {
      parsed = { item: entry.trim(), owner: null, deadline: null };
    }
    if (!parsed && entry && typeof entry === "object" && !Array.isArray(entry)) {
      const raw = entry as Record<string, unknown>;
      const item = typeof raw.item === "string" ? raw.item.trim() : "";
      if (item) {
        parsed = {
          item,
          owner: typeof raw.owner === "string" && raw.owner.trim() ? raw.owner.trim() : null,
          deadline: typeof raw.deadline === "string" && raw.deadline.trim() ? raw.deadline.trim() : null,
        };
      }
    }
    if (!parsed) return [];
    const key = [parsed.item, parsed.owner, parsed.deadline].map((item) => normalizedTextKey(item ?? "")).join("|");
    if (seen.has(key)) return [];
    seen.add(key);
    return [parsed];
  });
}

export function normalizedTextKey(value: string): string {
  return value
    .trim()
    .replace(/\s+/g, " ")
    .replace(/[。.!！?？]+$/g, "")
    .toLocaleLowerCase();
}

function markdownList(markdown: string, acceptedHeadings: string[]): string[] {
  const accepted = new Set(acceptedHeadings);
  let active = false;
  let fenced = false;
  const items: string[] = [];
  for (const rawLine of markdown.split("\n")) {
    if (/^\s{0,3}(```|~~~)/.test(rawLine)) {
      fenced = !fenced;
      continue;
    }
    if (fenced) continue;
    const headingMatch = rawLine.match(/^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$/);
    if (headingMatch) {
      active = accepted.has(headingMatch[1].trim());
      continue;
    }
    if (active && rawLine.startsWith("- ")) items.push(rawLine.slice(2).trim());
  }
  return strings(items);
}

function legacyMarkdownActionItem(value: string): MinutesActionItem {
  const metadata = value.match(/^(.*) \(owner: (.*), deadline: (.*)\)$/);
  if (!metadata) return { item: value, owner: null, deadline: null };
  return {
    item: metadata[1].trim(),
    owner: metadata[2].trim() || null,
    deadline: metadata[3].trim() || null,
  };
}

export function minutesActions(markdown: string, structured: Record<string, unknown> | null): MinutesActions {
  if (structured !== null) {
    return {
      decisions: strings(structured.decisions),
      actionItems: actionItems(structured.action_items ?? structured.actionItems),
      risks: strings(structured.risks),
      openQuestions: strings(structured.open_questions ?? structured.openQuestions),
    };
  }
  return {
    decisions: markdownList(markdown, ["已确认决策", "已确认重点", "决策"]),
    actionItems: markdownList(markdown, ["行动项", "待办"]).map(legacyMarkdownActionItem),
    risks: markdownList(markdown, ["风险"]),
    openQuestions: markdownList(markdown, ["未闭环问题", "待确认问题"]),
  };
}

interface ReviewQuestion {
  text: string;
  evidenceSegmentId: string | null;
}

export function mergeOpenQuestions(
  minuteQuestions: string[],
  pendingQuestions: OpenQuestionProjection[],
): ReviewQuestion[] {
  const merged = new Map<string, ReviewQuestion>();
  for (const text of minuteQuestions) {
    const key = normalizedTextKey(text);
    if (key) merged.set(key, { text, evidenceSegmentId: null });
  }
  for (const question of pendingQuestions) {
    const key = normalizedTextKey(question.text);
    if (!key) continue;
    const current = merged.get(key);
    merged.set(key, {
      text: current?.text ?? question.text,
      evidenceSegmentId: current?.evidenceSegmentId ?? question.evidenceSegmentIds[0] ?? null,
    });
  }
  return [...merged.values()];
}
