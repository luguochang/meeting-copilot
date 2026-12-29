import { useEffect } from "react";
import type { KnowledgeDetail, KnowledgeFolder, KnowledgeProject } from "../../api/knowledge";
import { useGuardedPopstate } from "../../components/useGuardedPopstate";

export type FormKind = "project" | "project-edit" | "folder" | "folder-edit" | "file" | "text" | "document-edit";

export interface Confirmation {
  text: string;
  action: () => void;
}

interface DraftState {
  guard: (proceed: () => void) => void;
  form: FormKind | null;
  confirmation: Confirmation | null;
  setForm: (form: FormKind | null) => void;
  setConfirmation: (confirmation: Confirmation | null) => void;
  busy: boolean;
  dirty: boolean;
  formDirty: boolean;
  projectEditing: boolean;
}

export function initialForm(kind: FormKind | null, project?: KnowledgeProject, folder?: KnowledgeFolder, detail?: KnowledgeDetail | null) {
  return {
    name: kind === "project-edit" ? project?.name ?? "" : kind === "folder-edit" ? folder?.name ?? "" :
      kind === "document-edit" ? detail?.document.title ?? "" : "",
    description: kind === "project-edit" ? project?.description ?? "" : "",
    parent: kind === "folder-edit" ? folder?.parentId ?? "" : kind === "document-edit" ? detail?.document.folderId ?? "" : folder?.id ?? "",
  };
}

export function usePageProtection({ guard, form, confirmation, busy, setForm, setConfirmation, dirty, projectEditing, formDirty }: DraftState) {
  const protectedDraft = dirty || projectEditing || formDirty;
  useGuardedPopstate(protectedDraft, guard);
  useEffect(() => {
    if (!form && !confirmation) return;
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        if (confirmation) setConfirmation(null);
        else guard(() => setForm(null));
        return;
      }
      if (event.key !== "Tab") return;
      const dialog = document.querySelector<HTMLElement>(".knowledge-modal-backdrop:not([hidden]) [role=dialog]");
      const elements = dialog?.querySelectorAll<HTMLElement>("button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled)");
      const first = elements?.[0]; const last = elements?.[elements.length - 1];
      if (event.shiftKey && document.activeElement === first && last) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last && first) { event.preventDefault(); first.focus(); }
    };
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [busy, confirmation, form, setForm, setConfirmation, guard]);
  useEffect(() => {
    if (!protectedDraft) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [protectedDraft]);
}

export function descendants(folders: KnowledgeFolder[], id: string): Set<string> {
  const ids = new Set([id]);
  for (let i = 0; i < folders.length; i += 1) folders.forEach((folder) => { if (folder.parentId && ids.has(folder.parentId)) ids.add(folder.id); });
  return ids;
}
export function folderOptions(folders: KnowledgeFolder[]): { folder: KnowledgeFolder; depth: number }[] {
  const results: { folder: KnowledgeFolder; depth: number }[] = []; const visited = new Set<string>();
  const walk = (parent: string | null, depth: number) => folders.filter((x) => x.parentId === parent).forEach((folder) => { if (visited.has(folder.id)) return; visited.add(folder.id); results.push({ folder, depth }); walk(folder.id, depth + 1); });
  walk(null, 0); folders.forEach((folder) => { if (!visited.has(folder.id)) results.push({ folder, depth: 0 }); }); return results;
}
