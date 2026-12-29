import type { MeetingApi } from "./clients/contracts";
import { ApiError, endpoint, errorMessage, responseBody, trimBaseUrl, type HttpTransport } from "./clients/http";
import * as meetings from "./clients/meetings";
import * as review from "./clients/review";
import * as providers from "./clients/providers";
import * as copilot from "./clients/copilot";
import * as notes from "./clients/notes";
import * as questions from "./clients/questions";

export type { CoachRequestOutcome, CoachRequestStatus, CoachRequestFailureCategory } from "./coachRequestOutcome";

type Args<F> = F extends (http: HttpTransport, ...args: infer A) => unknown ? A : never;

// Keep prototype methods for consumers that extend or spy on the original API.
export class HttpMeetingApi implements MeetingApi {
  readonly baseUrl: string;

  constructor(baseUrl = import.meta.env.VITE_API_BASE_URL ?? "") {
    this.baseUrl = trimBaseUrl(baseUrl);
  }

  private async request(path: string, init: RequestInit = {}): Promise<unknown> {
    const isMultipart = typeof FormData !== "undefined" && init.body instanceof FormData;
    const response = await fetch(endpoint(this.baseUrl, path), {
      ...init,
      headers: {
        Accept: "application/json",
        ...(init.body && !isMultipart ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
      },
    });
    const body = await responseBody(response);
    if (!response.ok) throw new ApiError(response.status, errorMessage(response.status, body), body);
    return body;
  }

  private get http(): HttpTransport {
    return { baseUrl: this.baseUrl, request: this.request.bind(this) };
  }

  createMeeting(...args: Args<typeof meetings.createMeeting>) { return meetings.createMeeting(this.http, ...args); }
  saveMeetingPreparation(...args: Args<typeof meetings.saveMeetingPreparation>) { return meetings.saveMeetingPreparation(this.http, ...args); }
  getImportReadiness(...args: Args<typeof meetings.getImportReadiness>) { return meetings.getImportReadiness(this.http, ...args); }
  importRecording(...args: Args<typeof meetings.importRecording>) { return meetings.importRecording(this.http, ...args); }
  importOriginalUrl(...args: Args<typeof meetings.importOriginalUrl>) { return meetings.importOriginalUrl(this.http, ...args); }
  retryImportJob(...args: Args<typeof meetings.retryImportJob>) { return meetings.retryImportJob(this.http, ...args); }
  updateMeetingTitle(...args: Args<typeof meetings.updateMeetingTitle>) { return meetings.updateMeetingTitle(this.http, ...args); }
  deleteMeeting(...args: Args<typeof meetings.deleteMeeting>) { return meetings.deleteMeeting(this.http, ...args); }
  getDataGovernanceSettings(...args: Args<typeof meetings.getDataGovernanceSettings>) { return meetings.getDataGovernanceSettings(this.http, ...args); }
  updateDataGovernanceSettings(...args: Args<typeof meetings.updateDataGovernanceSettings>) { return meetings.updateDataGovernanceSettings(this.http, ...args); }
  listMeetings(...args: Args<typeof meetings.listMeetings>) { return meetings.listMeetings(this.http, ...args); }
  listMeetingsPage(...args: Args<typeof meetings.listMeetingsPage>) { return meetings.listMeetingsPage(this.http, ...args); }
  getSnapshot(...args: Args<typeof meetings.getSnapshot>) { return meetings.getSnapshot(this.http, ...args); }
  getTranscript(...args: Args<typeof meetings.getTranscript>) { return meetings.getTranscript(this.http, ...args); }
  getSpeakers(...args: Args<typeof meetings.getSpeakers>) { return meetings.getSpeakers(this.http, ...args); }
  renameSpeaker(...args: Args<typeof meetings.renameSpeaker>) { return meetings.renameSpeaker(this.http, ...args); }
  getEvents(...args: Args<typeof meetings.getEvents>) { return meetings.getEvents(this.http, ...args); }
  getAudio(...args: Args<typeof meetings.getAudio>) { return meetings.getAudio(this.http, ...args); }
  createMixedAudio(...args: Args<typeof meetings.createMixedAudio>) { return meetings.createMixedAudio(this.http, ...args); }
  endMeeting(...args: Args<typeof meetings.endMeeting>) { return meetings.endMeeting(this.http, ...args); }
  getMeetingPreparation(...args: Args<typeof meetings.getMeetingPreparation>) { return meetings.getMeetingPreparation(this.http, ...args); }
  getMeetingPreparationVersions(...args: Args<typeof meetings.getMeetingPreparationVersions>) { return meetings.getMeetingPreparationVersions(this.http, ...args); }
  getChapters(...args: Args<typeof meetings.getChapters>) { return meetings.getChapters(this.http, ...args); }

  exportMeeting(...args: Args<typeof review.exportMeeting>) { return review.exportMeeting(this.http, ...args); }
  exportDiagnosticBundle(...args: Args<typeof review.exportDiagnosticBundle>) { return review.exportDiagnosticBundle(this.http, ...args); }
  saveReviewDocument(...args: Args<typeof review.saveReviewDocument>) { return review.saveReviewDocument(this.http, ...args); }
  getDocumentRevisions(...args: Args<typeof review.getDocumentRevisions>) { return review.getDocumentRevisions(this.http, ...args); }
  regenerateDocument(...args: Args<typeof review.regenerateDocument>) { return review.regenerateDocument(this.http, ...args); }
  retryReviewJob(...args: Args<typeof review.retryReviewJob>) { return review.retryReviewJob(this.http, ...args); }
  retryTranscriptCorrection(...args: Args<typeof review.retryTranscriptCorrection>) { return review.retryTranscriptCorrection(this.http, ...args); }
  saveFactStatus(...args: Args<typeof review.saveFactStatus>) { return review.saveFactStatus(this.http, ...args); }
  updateFact(...args: Args<typeof review.updateFact>) { return review.updateFact(this.http, ...args); }
  mergeFacts(...args: Args<typeof review.mergeFacts>) { return review.mergeFacts(this.http, ...args); }

  getLocalCapabilities(...args: Args<typeof providers.getLocalCapabilities>) { return providers.getLocalCapabilities(this.http, ...args); }
  importLocalCapabilityPackage(...args: Args<typeof providers.importLocalCapabilityPackage>) { return providers.importLocalCapabilityPackage(this.http, ...args); }

  getDiscussion(...args: Args<typeof copilot.getDiscussion>) { return copilot.getDiscussion(this.http, ...args); }
  updateDiscussion(...args: Args<typeof copilot.updateDiscussion>) { return copilot.updateDiscussion(this.http, ...args); }
  saveSuggestionFeedback(...args: Args<typeof copilot.saveSuggestionFeedback>) { return copilot.saveSuggestionFeedback(this.http, ...args); }
  requestCopilot(...args: Args<typeof copilot.requestCopilot>) { return copilot.requestCopilot(this.http, ...args); }
  setCopilotAutomatic(...args: Args<typeof copilot.setCopilotAutomatic>) { return copilot.setCopilotAutomatic(this.http, ...args); }
  requestRealtimeCoach(...args: Args<typeof copilot.requestRealtimeCoach>) { return copilot.requestRealtimeCoach(this.http, ...args); }
  getCoachRequestOutcome(...args: Args<typeof copilot.getCoachRequestOutcome>) { return copilot.getCoachRequestOutcome(this.http, ...args); }
  getCoachRequestStatus(...args: Args<typeof copilot.getCoachRequestStatus>) { return copilot.getCoachRequestStatus(this.http, ...args); }
  markCoachUiRendered(...args: Args<typeof copilot.markCoachUiRendered>) { return copilot.markCoachUiRendered(this.http, ...args); }
  markUiRendered(...args: Args<typeof copilot.markUiRendered>) { return copilot.markUiRendered(this.http, ...args); }

  listNotes(...args: Args<typeof notes.listNotes>) { return notes.listNotes(this.http, ...args); }
  listNotesPage(...args: Args<typeof notes.listNotesPage>) { return notes.listNotesPage(this.http, ...args); }
  getNote(...args: Args<typeof notes.getNote>) { return notes.getNote(this.http, ...args); }
  createNote(...args: Args<typeof notes.createNote>) { return notes.createNote(this.http, ...args); }
  updateNote(...args: Args<typeof notes.updateNote>) { return notes.updateNote(this.http, ...args); }
  deleteNote(...args: Args<typeof notes.deleteNote>) { return notes.deleteNote(this.http, ...args); }
  addNoteEvidence(...args: Args<typeof notes.addNoteEvidence>) { return notes.addNoteEvidence(this.http, ...args); }
  deleteNoteEvidence(...args: Args<typeof notes.deleteNoteEvidence>) { return notes.deleteNoteEvidence(this.http, ...args); }

  getAskThreads(...args: Args<typeof questions.getAskThreads>) { return questions.getAskThreads(this.http, ...args); }
  createMeetingEntity(...args: Args<typeof questions.createMeetingEntity>) { return questions.createMeetingEntity(this.http, ...args); }
  askMeeting(...args: Args<typeof questions.askMeeting>) { return questions.askMeeting(this.http, ...args); }
  pinAskMessage(...args: Args<typeof questions.pinAskMessage>) { return questions.pinAskMessage(this.http, ...args); }
}

export type * from "./clients/contracts";
export { ApiError } from "./clients/http";
export {
  fetchProviderStatus,
  fetchAsrRuntimeStatus,
  fetchMeetingCorrectionCapability,
  prepareLocalAsrRefiner,
  checkAsrCapturePreparation,
} from "./clients/providers";
