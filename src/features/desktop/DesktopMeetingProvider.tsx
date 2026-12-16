import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { useAuth } from "@/features/auth";
import { memosApi, memoKeys } from "@/features/memos/api";
import { isProcessing } from "@/features/memos/types";
import { crmApi, crmKeys, SESSION_QUERY_STALE_MS } from "@/lib/api/crm";
import { useIntegrations } from "@/features/integrations/hooks/useIntegrations";
import { CRM_PROVIDER_CONFIGS, type CRMProvider } from "@/features/integrations/types";
import { api } from "@/shared/lib/api-client";
import { homeKeys, todayKeys } from "@/features/today/api";
import { liveTickets } from "./liveTickets";
import { ROUTES } from "@/shared/lib/constants";
import { OverlayFeed, RowMemo, withTeam } from "@/lib/overlay-turns";
import { SteadyTails } from "@/lib/steady-tail";
import { openRepMic, serverEchoCancel, type EchoCancellation } from "@/lib/rep-mic";
import { findChosen, isUnusual, loadChoice, loadUsual, micDevices, micName, saveChoice, saveUsual, type MicChoice, type MicDevice } from "@/lib/desktop-mic";
import {
  encodeChannelAudio,
  hookMicPcm,
  liveAuthMessage,
  liveTranscriptionWsUrl,
  LIVE_STT_SAMPLE_RATE,
} from "@/lib/copilot-channel-stt";
import {
  applyChannelResult,
  applyVoice,
  meetingVoices,
  type MeetingVoice,
  resetChannel,
  normalizeMeetingTranscript,
  EMPTY_MEETING_TRANSCRIPT,
  meetingDisplayTurns,
  meetingRows,
  meetingHasSpeech,
  meetingOtherSideSpoke,
  silentRecordingNotice,
  lastLineOf,
  meetingLabelIn,
  meetingOverlay,
  meetingParticipants,
  meetingUploadText,
  settleMeeting,
  type MeetingDisplayTurn,
  type RowList,
  type MeetingSpeaker,
  type MeetingTranscript,
} from "@/lib/meeting-transcript";
import { draftSaveFor, meetingStartedLabel, sortDrafts, type CallSourceInfo, type MeetingDraft, type SavedSegments } from "@/lib/meeting-draft";
import { SpeakerTimeline } from "@/lib/speaker-timeline";
import { mayBeCalendarMeeting, meetingContactNow, meetingCrmGuestsNow, meetingPeopleNow, meetingSidesNow } from "@/lib/meeting-heads-up";
import { NO_TEAM, teamSide, type TeamSide } from "@/lib/meeting-team";
import { companyApi } from "@/features/company/api";
import { applyVoiceAction, parseVoiceCommand, voiceMessage, type VoiceAction } from "@/lib/voice-actions";
import { CALL_UPLOAD_RETRY_DELAYS_MS, withTransientRetries } from "@/lib/transient-retry";
import { addJob, dropJob, forIsland, patchJob, stateOfMemo, stopAutoOpen, type AfterCallJob } from "@/lib/after-call-jobs";
import { normalizePermissionStatus } from "@/lib/desktop-permissions";
import { getDesktopBridge, isDesktopHost, desktopPlatform, MEMO_CHANGED_EVENT } from "@/lib/desktop-host";
import { detectedCallContact, islandCallContact, islandRecordContact, latestOnly, lookupTarget, onScreenRecord, type CallPreview } from "@/lib/call-contact";
import { contactRecordUrl } from "@/lib/today";
import {
  POST_CALL_GIVE_UP_MS,
  UNDO_MS,
  callTypeFrom,
  contactsFrom,
  crmCompanyIdOf,
  crmFor,
  namesCheck,
  crmForType,
  emailFrom,
  leadStatusUpdate,
  meetingFrom,
  pollDelayMs,
  newTasksFrom,
  noteMarkdown,
  retypedTo,
  savedOnFrom,
  summaryLines,
  tasksForApprove,
  taskEditsFrom,
  withEdits,
  withLeadStatus,
  type ContactLike,
  type PostCall,
  type PostCallContact,
} from "@/lib/post-call";
import { playbooksApi } from "@/features/playbooks/api";
import { useLanguage } from "@/lib/i18n";
import { motionLabel } from "@/lib/motion-label";
import { INTERNAL_KEY, retagOptions, typeOptions, type TypeOption } from "@/lib/interactions";
import { prepsApi } from "@/features/preps/api";
import { LIVE_CHANNELS, byChannel, channelTypeOptions, type LiveChannel } from "@/lib/type-channels";
import {
  NO_CALL_TYPE,
  assistCallMode,
  callKind,
  callTypeShown,
  proposalDue,
  typeForMemo,
  withChannelTypes,
  withPick,
  withProposal,
  type CallTypeState,
  PREP_KEY,
  memoTypeKey,
} from "@/lib/live-call-type";
import { buildApproveExtraction, proposedFieldKey, type ProposedUpdate } from "@/lib/extraction-omit";
import { afterCallPoll, afterCallResolution, isNoConversation, noAnswerLogged, type CallSummary } from "@/lib/after-call";
import { callsApi } from "@/features/calls/api";
import { callEngine, reportCallStep } from "@/features/calling/callEngine";
import { isCallUp } from "@/lib/call-engine-state";
import { AudioHealth, peak, pcmLevel, SILENT_PEAK, SPEAKING_PEAK, type AudioIssue } from "@/lib/audio-health";
import { MicGain } from "@/lib/mic-gain";
import { LiveValue, MeetingLevels } from "@/lib/meeting-levels";
import { proposalLines, proposalWords } from "@/lib/proposal-lines";
import { isBrokenGrant, reportCallAudio, reportMicSilent } from "@/lib/audio-fix";

/** The app's own mic that is only digital silence this long has not been handed over: the page opens its own. */
const NATIVE_MIC_SILENT_MS = 3000;
/**
 * Where the app's own mic is asked for (Mac builds read it in a helper of its own, next to the call's audio). None yet:
 * on the same capture the server removed ~10 dB of echo from it against ~50 dB from the page's mic (2026-10-14, reason
 * not found), so the page's mic goes to the server's echo removal everywhere.
 */
const ASK_NATIVE_MIC_ON = new Set<string>();
/** One second of 16 kHz mono 16-bit silence: the call side's lead is sent in pieces this size. */
const SILENCE_CHUNK_BYTES = 32_000;

/** What the card reads from the review preview: the proposed changes, where the call lands and who it may be with. */
type PostCallPreview = {
  proposed_updates?: ProposedUpdate[];
  selected_deal?: { deal_id?: string; deal_name?: string | null } | null;
  selected_contact?: ContactLike | null;
  contact_candidates?: ContactLike[] | null;
  deal_creatable?: boolean;
} & Parameters<typeof savedOnFrom>[0];

export type MeetingPhase = "idle" | "starting" | "live" | "stopping" | "uploading";

/** A Vocify call (dialled from the island or the dock) the page transcribes live from its own two sides. */
export type VocifyCallSession = {
  callSid: string;
  streams: { local: MediaStream; remote: MediaStream };
  contact: MeetingDraft["contact"] | null;
};

export type TypeChoice = { key: string; label: string };
/** Both channels' types at once, so the menu can list them under "Llamadas" and "Reuniones" (a type of both is in both);
 * `general` are the ones outside any channel (Interna), listed once at the end. */
export type ChannelTypes = {
  groups: { key: "call" | "meeting"; label: string; options: TypeChoice[] }[];
  general: TypeChoice[];
};

type DemoBuyerOption = { id: string; name: string; prospect: string | null };

export type CallTypeMenu = {
  options: { key: string; label: string }[];
  channel: ({ selected: "call" | "meeting"; fixed: boolean; options: { key: "call" | "meeting"; label: string }[] } & Partial<ChannelTypes>) | null;
};

export type DesktopMeeting = {
  available: boolean;
  phase: MeetingPhase;
  /** The recording's clock ("12:04"): read with `useLive` (not React state), so its tick redraws only what shows it. */
  elapsed: LiveValue<string>;
  /** Recording continues but nothing is transcribed and the timer holds. */
  paused: boolean;
  pause: () => void;
  resume: () => void;
  /** 0–1 loudness of each side, for the live bars and live help's pause: read with `useMeetingLevels` (not React state). */
  levels: MeetingLevels;
  /** Each side is talking, or its words are still being transcribed (shown as the typing bubble; only some STT providers say). */
  speaking: { you: boolean; them: boolean };
  /** Audio that should be arriving isn't (a muted mic, call audio macOS won't hand over); null while it flows. */
  audioIssue: AudioIssue;
  error: string | null;
  warning: string | null;
  /** The conversation's rows: read the latest ones by index (`at`, `slice`); the whole call is `slice()`. */
  turns: RowList<MeetingDisplayTurn>;
  /** The voices heard on the other side (when the backend tells them apart), and what the rep can do to them. */
  voices: MeetingVoice[];
  /** Who the calendar says is in this meeting (none on a phone call): a voice is named by picking one. */
  people: string[];
  changeVoices: (action: VoiceAction) => void;
  notes: string;
  setNotes: (notes: string) => void;
  /** Meetings that could not be sent yet, oldest first. */
  pending: MeetingDraft[];
  /** Whether unsent meetings survive a quit (the host keeps drafts on disk). */
  savedOnDevice: boolean;
  /** The CRM contact of the call being recorded, when the island knew it. */
  contact: MeetingDraft["contact"] | null;
  /** The call's type: Vocify's proposal (`proposed`) or the rep's pick. Live help uses its playbook. `PREP_KEY`: the call
   * runs on the contact's preparation (`prep`). */
  callType: { key: string | null; proposed: boolean };
  /** The preparation of the call's contact, offered first in the island's type menu: its id, name and own type. */
  prep: { id: string; name: string; motionKey: string | null } | null;
  /** How live help should treat the call, from the platform that caught it. */
  callMode: "softphone" | "meeting";
  /** This recording's id (its draft's), the same for everything live help logs about the call; null before one starts. */
  callId: string | null;
  /** What the island's type menu offers for the call being recorded (the channel's types; the channel when types go by
   * channel); null when there is nothing to choose. */
  typeMenu: CallTypeMenu | null;
  /** The demo buyer picked for this call in the island (Ajustes > Comprador demo, switched on): live help answers as
   * that company. Null: the company's own help, always the case unless the rep picks one. */
  demoBuyerId: string | null;
  /** The rep's pick of type for this call (null: Vocify decides), the same as a pick in the island. */
  /** `channel`: the type was picked under the other channel's heading, so the call switches to it with the type. */
  pickCallType: (key: string | null, channel?: "call" | "meeting") => void;
  /** The rep's switch of channel for this call (types by channel), the same as in the island. */
  pickChannel: (kind: "call" | "meeting") => void;
  start: () => Promise<void>;
  /** Starts a recording and stays on this page (Inicio keeps its chat). False when it did not go live. */
  startHere: () => Promise<boolean>;
  /** Live transcript and help for a Vocify call; its memo comes from the call recording, not from here. */
  startCall: (session: VocifyCallSession) => Promise<void>;
  /** A Vocify call ended without a live session (its audio never reached the page): still follow its memo. */
  followCall: (callSid: string, contactName: string | null) => void;
  /** The island opened a call on the rep's own phone: the recording it starts next is with this contact, in that app.
   * Null forgets it (the phone could not open the call). */
  expectPhoneCall: (call: { contact: MeetingDraft["contact"] | null; source: CallSourceInfo } | null) => void;
  /** The CRM record the island offers on screen; the island's Record takes its contact. Null when the offer is gone. */
  offerOnScreen: (preview: CallPreview | null) => void;
  /** The CRM record in the frontmost browser, offered or not (Vocify may not be the one dialing: Ringover, Aircall). A
   * recording takes its contact and its deal or company; the after-call card shows where it goes before saving. */
  notePage: (preview: CallPreview | null) => void;
  stop: () => Promise<void>;
  retryPending: () => Promise<void>;
};

const MAX_RECONNECTS = 5;
/** The server's words stopped coming back (its speech-to-text is failing): what the rep is told, here and on the island. */
const TRANSCRIPT_PAUSED = "Transcript paused: we may be updating our servers. Your call is still being recorded.";
/** The server answers CloseStream with EndOfTranscript as soon as the last finals are flushed (well under a second),
 * and gives up after 3 s; this waits a second longer so its answer always wins. */
const DRAIN_MS = 4000;
/** Worst case a crash loses this much transcript. */
const SAVE_EVERY_MS = 2000;
/** The calls the rep has dealt with that the island keeps in reach: how many, and for how long. */
const DONE_JOBS_KEPT = 6;
const DONE_JOB_FOR_MS = 10 * 60 * 1000;

export const DesktopMeetingContext = createContext<DesktopMeeting | null>(null);

function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
  const s = String(total % 60).padStart(2, "0");
  return h ? `${h}:${m}:${s}` : `${m}:${s}`;
}

function newDraftId(): string {
  return crypto.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}


const SYSTEM_SETTINGS = "/dashboard/settings/system";

/** A recording that can't start because the mic or call audio isn't allowed (or isn't reachable). */
class PermissionMissing extends Error {}

/** The Vocify call's source on its memo draft: always a phone call. */
const VOCIFY_CALL_SOURCE: CallSourceInfo = { name: "Vocify", kind: "call" };
/** The island's search for, and pick of, who the recording is with (desktop controller `recordingContact`). */
const CONTACT_COMMAND = "contact:";

/** Only a change the meter can show re-renders: silence settles at 0 and stays put. */
function levelStep(value: number): number {
  return Math.round(value * 20) / 20;
}

export function DesktopMeetingProvider({ children }: { children: ReactNode }) {
  const available = isDesktopHost();
  const savedOnDevice = Boolean(getDesktopBridge()?.drafts);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const { t, language } = useLanguage();
  const integrations = useIntegrations();
  const { data: crmPrefs } = useQuery({ queryKey: crmKeys.preferences(), queryFn: () => crmApi.getCrmPreferences(), staleTime: SESSION_QUERY_STALE_MS });
  // With two CRMs connected, the one memos are written to (the primary), else the first connected.
  const connectedCrms = integrations.data?.filter((connection) => connection.status === "connected") ?? [];
  const connected = (connectedCrms.find((connection) => connection.id === crmPrefs?.primary_crm_connection_id) ?? connectedCrms[0])?.provider;
  /** The CRM the island names in its card; read when a call ends. */
  const crmNameRef = useRef<string | null>(null);
  crmNameRef.current = connected ? CRM_PROVIDER_CONFIGS[connected as CRMProvider]?.name ?? null : null;
  const hubspotConnectedRef = useRef(false);
  hubspotConnectedRef.current = connected === "hubspot";
  /** Where a contact's record lives in the connected CRM (HubSpot or Pipedrive): the card links to it once it is updated. */
  const recordCrm =
    connectedCrms.find((connection) => connection.provider === connected && (connection.provider === "hubspot" || connection.provider === "pipedrive")) ??
    connectedCrms.find((connection) => connection.provider === "hubspot" || connection.provider === "pipedrive");
  const contactUrlRef = useRef<(contactId: string | null | undefined) => string | null>(() => null);
  contactUrlRef.current = (contactId) =>
    contactRecordUrl(recordCrm?.provider ?? null, recordCrm?.metadata?.portalId ?? null, contactId ?? null, recordCrm?.metadata);
  /** A type's name as the memo page shows it: the company's label, else the catalog's. */
  const typeName = useCallback(
    (key: string, label?: string | null) => label || t.product.pb2.typeLabels[key] || motionLabel(key, t.product.motions),
    [t],
  );

  const [phase, setPhaseState] = useState<MeetingPhase>("idle");
  const [transcript, setTranscript] = useState<MeetingTranscript>(EMPTY_MEETING_TRANSCRIPT);
  const elapsed = useRef(new LiveValue("00:00")).current;
  const [paused, setPaused] = useState(false);
  const pausedRef = useRef(false);
  const pausedAtRef = useRef(0);
  const pausedTotalRef = useRef(0);
  const levels = useRef(new MeetingLevels()).current;
  const levelRef = useRef({ you: 0, them: 0 });
  const [speaking, setSpeaking] = useState({ you: false, them: false });
  const [audioIssue, setAudioIssue] = useState<AudioIssue>(null);
  const healthRef = useRef<AudioHealth | null>(null);
  const audioIssueRef = useRef<AudioIssue>(null);
  /** This recording's mic has sent sound: a warning left from an earlier one is cleared once. */
  const micHeardRef = useRef(false);
  /** The call audio's process died (the Mac's own report); silence checks never clear that. */
  const callAudioDiedRef = useRef(false);
  /** Sides whose words stopped coming back from the server (its speech-to-text failing): the transcript is paused. */
  const stalledRef = useRef<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  const [pending, setPending] = useState<MeetingDraft[]>([]);
  const [notes, setNotesState] = useState("");
  const notesRef = useRef("");
  const [contact, setContact] = useState<MeetingDraft["contact"] | null>(null);
  const [prep, setPrep] = useState<{ id: string; name: string; motionKey: string | null } | null>(null);
  const prepRef = useRef<{ id: string; name: string; motionKey: string | null } | null>(null);
  /** The recording is saved on a deal or company from the page (its draft's `record`): with no contact either, the island warns. */
  const [onRecord, setOnRecord] = useState(false);
  /** While recording: the rep's search for who the call is with (the island's picker), and the draft whose contact the rep
   * picked, which a CRM page read later never replaces. */
  const [contactSearch, setContactSearch] = useState<{ query: string; results: PostCallContact[]; busy: boolean } | null>(null);
  const contactPickedRef = useRef<string | null>(null);
  /** Who the call detected by the island is with; the next recording takes it. */
  const callContactRef = useRef<MeetingDraft["contact"] | null>(null);
  /** The contact last taken from the calendar's meeting: dropped if the call turns out to be in an app that is no meeting. */
  const calendarContactRef = useRef<string | null>(null);
  /** The CRM record the island offers on screen right now. */
  const onScreenRef = useRef<CallPreview | null>(null);
  /** The CRM record in the frontmost browser, whether or not the island offers to call it. */
  const pageRef = useRef<CallPreview | null>(null);
  /** The deal or company of the call the island detected (its CRM page). */
  const callRecordRef = useRef<{ dealId?: string; companyId?: string } | null>(null);
  /** Counts every recording start and end: a CRM page lookup's answer goes only to the call it was asked for (lookupTarget). */
  const recordingSeqRef = useRef(0);
  /** Where the detected call happens (app or page), as the Mac told us. */
  const callSourceRef = useRef<CallSourceInfo | null>(null);
  /** The island opened a call on the rep's phone: the next recording is that call. */
  const phoneCallRef = useRef(false);
  /** The recording (draft id) that is a call on the rep's phone: unanswered, it is not kept. */
  const phoneDraftRef = useRef<string | null>(null);
  /** The memo the island is following after a call; `cancelled` stops an older follow. */
  const postCallRef = useRef<{
    run: { cancelled: boolean };
    state: PostCall;
    proposed: ProposedUpdate[];
    /** The memo's CRM contact, when it has one. */
    contactId?: string;
    /** The deal the preview landed on (the contact's only open deal): the save goes there too. */
    dealId?: string;
    undoTimer?: number;
    /** The CRM write waiting out its Undo: it still goes if the card is closed or the next call starts before then. */
    pendingWrite?: () => void;
    /** Every type the call could be, in the order the memo page lists them. */
    typeOrder?: string[];
    /** The CRM part as the memo has it, kept for when the type changes back from internal. */
    crm?: Pick<PostCall, "stage" | "changes" | "canApprove" | "note">;
  } | null>(null);

  /** The call's type while recording: Vocify proposes, the rep's pick is final. */
  const [callType, setCallTypeState] = useState<CallTypeState>(NO_CALL_TYPE);
  const [typeMenu, setTypeMenu] = useState<CallTypeMenu | null>(null);
  const [demoBuyerId, setDemoBuyerId] = useState<string | null>(null);
  const demoBuyerIdRef = useRef<string | null>(null);
  const demoBuyersRef = useRef<DemoBuyerOption[]>([]);
  // The company's own name heads the menu's "whose help" section (the first option: no demo buyer).
  const ownCompanyRef = useRef("");
  ownCompanyRef.current = user?.company?.name || "Vocify";
  const callTypeRef = useRef<CallTypeState>(NO_CALL_TYPE);
  /** The company's types the island offers, once loaded. */
  const typeOptionsRef = useRef<{ key: string; label: string }[]>([]);
  // Every type of the company (GET /playbooks) for this recording: the island's options are the
  // channel's ones, recomputed when the rep switches the channel.
  const allTypesRef = useRef<{ options: TypeOption[]; payload: unknown } | null>(null);
  const channelLabelsRef = useRef<Record<string, string>>(t.product.interactions.channel);
  channelLabelsRef.current = t.product.interactions.channel;
  const channelPluralRef = useRef<Record<string, string>>(t.product.interactions.channels);
  channelPluralRef.current = t.product.interactions.channels;
  /** The model proposals asked this call (at most two). */
  // `attempts` per channel (a switch starts them again), `total` for the whole call.
  const proposalRef = useRef({ attempts: 0, total: 0, lastConfident: false, busy: false });
  const [callMode, setCallMode] = useState<"softphone" | "meeting">("meeting");
  const [callId, setCallId] = useState<string | null>(null);

  const phaseRef = useRef<MeetingPhase>("idle");
  const transcriptRef = useRef<MeetingTranscript>(EMPTY_MEETING_TRANSCRIPT);
  const draftRef = useRef<{
    id: string;
    startedAt: number;
    contact?: MeetingDraft["contact"];
    record?: MeetingDraft["record"];
    source?: CallSourceInfo;
    channel?: MeetingDraft["channel"];
    type?: string;
    typeSource?: MeetingDraft["typeSource"];
  } | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const recoveredForRef = useRef<string | null>(null);
  const userIdRef = useRef("");
  const wsRef = useRef<WebSocket | null>(null);
  /** Audio bytes sent to the current session, per side: the call side's first frame is lined up with the mic's. */
  const sentBytesRef = useRef<Record<MeetingSpeaker, number>>({ rep: 0, prospect: 0 });
  /** Which sides have had their first words transcribed in this recording (logged once each). */
  const firstWordsRef = useRef<{ rep?: boolean; prospect?: boolean }>({});
  /** Who the meeting app showed speaking, timed on the other side's audio clock (page recording only). */
  const speakersRef = useRef<{ timeline: SpeakerTimeline; clockAt: number | null } | null>(null);
  /** The live service's pass for this recording, sent first on every connection. */
  const ticketRef = useRef<string | null>(null);
  /** The Mac app is recording this meeting itself; the page only mirrors its transcript. */
  const nativeRef = useRef(false);
  /** What the island shows of the words still being transcribed (see SteadyTails). */
  const steadyRef = useRef(new SteadyTails());
  /** The segments the desktop app holds of this draft: a save sends only what came after them (see draftSaveFor). */
  const savedSegmentsRef = useRef<SavedSegments>(null);
  /** What the island holds of the overlay: only what changed is sent (see OverlayFeed). */
  const overlayFeedRef = useRef(new OverlayFeed());
  /** Overlays sent to the island since the last memory line in the app's log, and their bytes. */
  const overlaySendsRef = useRef(0);
  const overlayBytesRef = useRef(0);
  /** Each side's loudest sample and the transcriber's results since the last minute line in the app's log. */
  const minuteAudioRef = useRef({ youPeak: 0, themPeak: 0, repResults: 0, prospectResults: 0 });
  // The island is sent from callbacks that outlive a render: they read the rep's language from here.
  const languageRef = useRef(language);
  languageRef.current = language;
  /** Sides the server says are talking (or whose chunk is being transcribed), for the island's waiting dots. */
  const speakingRef = useRef<{ rep: boolean; prospect: boolean }>({ rep: false, prospect: false });
  const ctxRef = useRef<AudioContext | null>(null);
  const micRef = useRef<MediaStream | null>(null);
  /** The desktop app captures the mic with the call (raw, on the call audio's clock): the server takes the echo out. */
  const nativeMicRef = useRef(false);
  /** A meeting recorded here (the mic plus what the computer plays): the server takes the call's echo out of the mic. */
  const echoCancelRef = useRef(false);
  /** What the page's mic applied (null until it is open). "all" already took the call's echo out, so the server leaves the mic alone. */
  const micEchoRef = useRef<EchoCancellation | null>(null);
  const releaseAudioRef = useRef<Array<() => void>>([]);
  /** The mic picked in the island or the app's menu (null: the system's default), and the mics the page can see. */
  const micChoiceRef = useRef<MicChoice | null>(loadChoice());
  const micListRef = useRef<{ devices: MicDevice[]; defaultLabel: string | null }>({ devices: [], defaultLabel: null });
  /** The mic recording now, and whether the island says it is not the rep's usual one. */
  const micUseRef = useRef<{ inUse: string | null; notice: boolean }>({ inUse: null, notice: false });
  /** While the page's mic records the rep: moves the recording onto the picked mic without stopping it. */
  const switchMicRef = useRef<(() => Promise<void>) | null>(null);
  const timerRef = useRef<number | null>(null);
  const reconnectsRef = useRef(0);
  /** Set while the recording is a Vocify call: the server records it, so nothing is uploaded or kept on disk. */
  const vocifyCallRef = useRef<VocifyCallSession | null>(null);
  /** Who a meeting going on in the calendar is with in the CRM (its first guest found there): only when the recording can
   * be that meeting (a meeting app, or no app at all), never for a call in another app, a phone call or a Vocify call. */
  const invitedContact = useCallback((): MeetingDraft["contact"] | null => {
    if (vocifyCallRef.current || phoneCallRef.current || !mayBeCalendarMeeting(callSourceRef.current)) return null;
    const invited = meetingContactNow();
    if (invited) calendarContactRef.current = invited.hubspotId;
    return invited;
  }, []);
  const startRef = useRef<(call?: VocifyCallSession, options?: { contact?: MeetingDraft["contact"] | null }) => Promise<void>>(async () => {});
  const stopRef = useRef<() => Promise<void>>(async () => {});
  const discardRef = useRef<() => Promise<void>>(async () => {});
  const pauseRef = useRef<() => void>(() => {});
  const resumeRef = useRef<() => void>(() => {});

  const setPhase = useCallback((next: MeetingPhase) => {
    phaseRef.current = next;
    setPhaseState(next);
  }, []);

  /** The island and the app's menu: the mics, the picked one, and which one records now. */
  const pushMic = useCallback(() => {
    const list = micListRef.current;
    getDesktopBridge()?.shell.setState({
      mic: { devices: list.devices, defaultLabel: list.defaultLabel, chosen: micChoiceRef.current, ...micUseRef.current },
    });
  }, []);

  const listMics = useCallback(async () => {
    const all = await navigator.mediaDevices?.enumerateDevices?.().catch(() => null);
    if (!all) return;
    micListRef.current = micDevices(all);
    pushMic();
  }, [pushMic]);

  /** `fixInSettings`: a permission is what's missing, so the toast takes the rep to where it is turned on. */
  const fail = useCallback(
    (message: string, fixInSettings = false) => {
      setError(message);
      toast.error(
        message,
        fixInSettings ? { action: { label: "Open Settings", onClick: () => navigate(SYSTEM_SETTINGS) } } : undefined,
      );
    },
    [navigate],
  );

  const currentDraft = useCallback((): MeetingDraft | null => {
    const meta = draftRef.current;
    if (!meta) return null;
    return {
      ...meta,
      userId: userIdRef.current,
      updatedAt: Date.now(),
      transcript: transcriptRef.current,
      notes: notesRef.current,
    };
  }, []);

  const saveDraftNow = useCallback(() => {
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const draft = currentDraft();
    // A Vocify call is recorded by the carrier: a draft on disk would be uploaded later as a second memo.
    if (vocifyCallRef.current) return;
    if (draft && (meetingHasSpeech(draft.transcript) || draft.notes?.trim())) {
      const drafts = getDesktopBridge()?.drafts;
      const save = draftSaveFor(draft, savedSegmentsRef.current, Boolean(drafts?.append));
      // Taken as saved now: the desktop app takes saves in the order they come. One it refuses makes the next a whole draft.
      savedSegmentsRef.current = { id: draft.id, segments: draft.transcript.segments };
      const refused = () => {
        savedSegmentsRef.current = null;
      };
      const sent = save.kind === "append" ? drafts?.append?.(save) : drafts?.save(draft);
      void sent?.then((res) => !res?.ok && refused()).catch(refused);
    }
  }, [currentDraft]);

  const scheduleSave = useCallback(() => {
    if (saveTimerRef.current) return;
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null;
      saveDraftNow();
    }, SAVE_EVERY_MS);
  }, [saveDraftNow]);

  /** The call's type changed: the memo, the island's chip and live help follow it. */
  const applyCallType = useCallback((next: CallTypeState) => {
    callTypeRef.current = next;
    const buyers = demoBuyersRef.current;
    // Switched-on demo buyers: the same menu offers "whose help" for this call, the company's own first.
    const profiles = buyers.length
      ? {
          selected: demoBuyerIdRef.current,
          options: [
            { key: null, label: ownCompanyRef.current },
            ...buyers.map((buyer) => ({ key: buyer.id, label: buyer.name, ...(buyer.prospect && { detail: buyer.prospect }) })),
          ],
        }
      : null;
    setCallTypeState(next);
    const shown = callTypeShown(next);
    if (draftRef.current) {
      const chosen = typeForMemo(next);
      // On the preparation, the memo carries the preparation's own type (a real one the call reading and coaching know).
      const memoKey = chosen ? memoTypeKey(chosen.key, prepRef.current?.motionKey ?? null) : null;
      const forMemo = chosen && memoKey ? { ...chosen, key: memoKey } : null;
      if (forMemo) {
        draftRef.current.type = forMemo.key;
        draftRef.current.typeSource = forMemo.source;
      } else {
        delete draftRef.current.type;
        delete draftRef.current.typeSource;
      }
    }
    const all = allTypesRef.current;
    const draft = draftRef.current;
    // Types by channel: the island also shows the channel, switchable unless the call is Vocify's own.
    const fixed = Boolean(vocifyCallRef.current);
    const channel =
      all && draft && byChannel(all.payload)
        ? {
            selected: callKind(draft),
            fixed,
            options: LIVE_CHANNELS.map((key) => ({ key, label: channelLabelsRef.current[key] })),
            // A Vocify call never switches channel: its menu stays the channel's own types.
            ...(!fixed && {
              groups: LIVE_CHANNELS.map((key) => ({
                key,
                label: channelPluralRef.current[key],
                options: channelTypeOptions(all.options, all.payload, key)
                  .filter((option) => option.key !== INTERNAL_KEY)
                  .map(({ key: typeKey, label }) => ({ key: typeKey, label })),
              })),
              general: all.options.filter((option) => option.key === INTERNAL_KEY).map(({ key: typeKey, label }) => ({ key: typeKey, label })),
            }),
          }
        : null;
    if (typeOptionsRef.current.length || channel || profiles) {
      getDesktopBridge()?.shell.setState({
        liveType: {
          selected: shown.key,
          proposed: shown.proposed,
          options: typeOptionsRef.current,
          ...(channel && { channel }),
          // The contact's preparation, first in the island's menu with its mark.
          ...(prepRef.current && { prep: { key: PREP_KEY, label: prepRef.current.name } }),
          // Switched-on demo buyers: whose live help the call gets.
          ...(profiles && { profiles }),
        },
      });
    }
    setTypeMenu(typeOptionsRef.current.length || channel ? { options: typeOptionsRef.current, channel: channel as CallTypeMenu["channel"] } : null);
  }, []);

  /** The island's type options: the channel's types with types by channel, else the published ones. */
  const optionsForCall = useCallback((): { key: string; label: string }[] => {
    const all = allTypesRef.current;
    if (!all) return [];
    const offered = byChannel(all.payload)
      ? channelTypeOptions(all.options, all.payload, callKind(draftRef.current ?? {}))
      : retagOptions(all.options);
    // The contact's preparation first: the call runs on it unless the rep picks a type.
    const own = prepRef.current ? [{ key: PREP_KEY, label: prepRef.current.name }] : [];
    return [...own, ...offered.map(({ key, label }) => ({ key, label }))];
  }, []);

  /** Vocify's free guess for the call as it is now (channel and contact). */
  const guessCallType = useCallback(async () => {
    const draft = draftRef.current;
    const guess = await api
      .post<{ type: string | null }>("/copilot/call-type/guess", {
        interaction_kind: draft ? callKind(draft) : "meeting",
        ...(draft?.contact?.hubspotId && { contact_id: draft.contact.hubspotId }),
      })
      .catch(() => null);
    if (phaseRef.current !== "live" || draftRef.current !== draft || !guess?.type) return;
    if (callTypeRef.current.vocify === PREP_KEY) return;
    if (!typeOptionsRef.current.some((option) => option.key === guess.type)) return;
    applyCallType(withProposal(callTypeRef.current, guess.type));
  }, [applyCallType]);

  /**
   * The island's transcript, with the words still being transcribed shown only once they stop changing (the
   * transcript itself keeps the live guess). Sent again from the clock while words wait, only when it changed.
   */
  const sendOverlay = useCallback((state: MeetingTranscript) => {
    // A native recording draws the island itself.
    if (nativeRef.current) return;
    const view = steadyRef.current.view(state, performance.now());
    const prospect = vocifyCallRef.current?.contact?.name ?? null;
    const language = languageRef.current;
    const rows = meetingRows(view);
    const voices = meetingVoices(view);
    const labelledVoices = voices.map((voice) => ({ ...voice, label: meetingLabelIn(voice.label, language) ?? voice.label }));
    // Who the calendar says is in this meeting: the island names a voice by picking one (a phone call has its contact).
    const people = voices.length && !vocifyCallRef.current ? meetingPeopleNow() : [];
    const lastLine = lastLineOf(rows);
    // The rep's colleagues: their lines are marked as the rep's side, and the island lists them apart to name a voice with.
    const team = teamRef.current;
    const change = overlayFeedRef.current.next(rows, { prospect, language, team }, voices.length >= 2, speakingRef.current, JSON.stringify({ lastLine, voices: labelledVoices, people, team: team.names }));
    if (!change) return;
    // An island that takes changes gets only those (`from`, then the turns from there); any other gets the whole list.
    const incremental = getDesktopBridge()?.shell.overlayDelta === true;
    const overlay = incremental
      ? { from: change.from, turns: change.turns.slice(change.from), voices: labelledVoices, people, team: team.names }
      : { turns: change.turns.slice(), voices: labelledVoices, people, team: team.names };
    overlaySendsRef.current += 1;
    overlayBytesRef.current += JSON.stringify(overlay).length;
    getDesktopBridge()?.shell.setState({ lastLine, overlay });
  }, []);

  // Once a minute while recording, in the desktop app's log: what this page holds. A 40-minute meeting grew it from 180
  // to 526 MB and froze a rep's computer (Movertis, 2026-11-17); these say which of them grows with the call.
  useEffect(() => {
    if (phase !== "live") return;
    const started = Date.now();
    overlaySendsRef.current = 0;
    overlayBytesRef.current = 0;
    const id = window.setInterval(() => {
      const heap = (performance as Performance & { memory?: { usedJSHeapSize: number; totalJSHeapSize: number } }).memory;
      const mb = (bytes: number) => Math.round(bytes / 1048576);
      getDesktopBridge()?.shell.log?.("call:memory", {
        minute: Math.round((Date.now() - started) / 60000),
        heapMB: heap ? mb(heap.usedJSHeapSize) : null,
        heapTotalMB: heap ? mb(heap.totalJSHeapSize) : null,
        socketQueuedKB: wsRef.current ? Math.round(wsRef.current.bufferedAmount / 1024) : null,
        // Bytes of overlay sent to the island this minute (only what changed, when the island takes changes).
        overlayKB: Math.round(overlayBytesRef.current / 1024),
        overlaySends: overlaySendsRef.current,
        segments: transcriptRef.current.segments.length,
        domNodes: document.getElementsByTagName("*").length,
        // Whether each side's audio is heard at all (loudest sample, 0-32767), what reached the server, and whether
        // words came back: a side with no peak is silent at the source, one with a peak and no words is lost after.
        ...minuteAudioRef.current,
        sentKB: { rep: Math.round(sentBytesRef.current.rep / 1024), prospect: Math.round(sentBytesRef.current.prospect / 1024) },
        socket: wsRef.current ? ["connecting", "open", "closing", "closed"][wsRef.current.readyState] : "none",
      });
      overlaySendsRef.current = 0;
      overlayBytesRef.current = 0;
      minuteAudioRef.current = { youPeak: 0, themPeak: 0, repResults: 0, prospectResults: 0 };
    }, 60_000);
    return () => window.clearInterval(id);
  }, [phase]);

  const updateTranscript = useCallback(
    (next: MeetingTranscript) => {
      if (next === EMPTY_MEETING_TRANSCRIPT) steadyRef.current = new SteadyTails();
      transcriptRef.current = next;
      setTranscript(next);
      sendOverlay(next);
      if (draftRef.current) scheduleSave();
    },
    [scheduleSave, sendOverlay],
  );

  const setNotes = useCallback(
    (next: string) => {
      notesRef.current = next;
      setNotesState(next);
      if (draftRef.current) scheduleSave();
    },
    [scheduleSave],
  );

  const clearNotes = useCallback(() => {
    notesRef.current = "";
    setNotesState("");
  }, []);

  /** Creates the memo, then forgets the draft. Throws when the send fails. */
  const sendDraft = useCallback(
    async (draft: MeetingDraft): Promise<string> => {
      const res = await memosApi.uploadTranscriptAndExtract(meetingUploadText(draft.transcript), {
        interactionKind: callKind(draft),
        callSource: draft.source?.name,
        // An app of no known kind (a dialer Vocify does not know) is a call all the same: never the calendar's meeting.
        callSourceKind: draft.source ? draft.source.kind ?? "unknown" : undefined,
        salesMotionKey: draft.type,
        typeSource: draft.typeSource ?? "vocify",
        sourceType: "meeting_transcript",
        speakersVerified: true,
        notes: draft.notes,
        hubspotContactId: draft.contact?.hubspotId,
        hubspotDealId: draft.record?.dealId,
        crmCompanyId: draft.record?.companyId,
        participants: meetingParticipants(draft.transcript),
        recordingStartedAt: new Date(draft.startedAt).toISOString(),
        captureId: draft.id,
      });
      await getDesktopBridge()?.drafts?.remove(draft.id);
      queryClient.invalidateQueries({ queryKey: memoKeys.lists() });
      return res.id;
    },
    [queryClient],
  );

  const releaseAudio = useCallback(async () => {
    if (timerRef.current) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    levelRef.current = { you: 0, them: 0 };
    levels.set({ you: 0, them: 0 });
    setSpeaking({ you: false, them: false });
    speakingRef.current = { rep: false, prospect: false };
    healthRef.current = null;
    callAudioDiedRef.current = false;
    audioIssueRef.current = null;
    micHeardRef.current = false;
    setAudioIssue(null);
    releaseAudioRef.current.forEach((release) => release());
    releaseAudioRef.current = [];
    speakersRef.current = null;
    micRef.current?.getTracks().forEach((track) => track.stop());
    micRef.current = null;
    micUseRef.current = { inUse: null, notice: false };
    pushMic();
    await getDesktopBridge()?.systemAudio.stop();
    await ctxRef.current?.close().catch(() => {});
    ctxRef.current = null;
  }, [levels, pushMic]);

  // A phone call has one person on the other side: its lines are never split into voices.
  const onPhoneCall = useCallback(() => {
    const draft = draftRef.current;
    return Boolean(vocifyCallRef.current) || (draft?.channel ?? draft?.source?.kind ?? callSourceRef.current?.kind) === "call";
  }, []);

  // The socket opened as a phone call or a meeting; a call that turns out to be a meeting (named after Record, or switched
  // by the rep) has its voices told apart from then on, and the other way round.
  const tellVoices = useCallback(() => {
    const ws = wsRef.current;
    if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "Voices", on: !onPhoneCall() }));
  }, [onPhoneCall]);

  const openSocket = useCallback(() => {
    // A new session times its audio from zero again: who spoke is timed from its first audio too.
    if (speakersRef.current) speakersRef.current = { timeline: new SpeakerTimeline(), clockAt: null };
    sentBytesRef.current = { rep: 0, prospect: 0 };
    const echoCancel = serverEchoCancel(echoCancelRef.current, nativeMicRef.current, micEchoRef.current);
    const ws = new WebSocket(liveTranscriptionWsUrl(userIdRef.current, { echoCancel, captureId: draftRef.current?.id, voices: !onPhoneCall() }));
    wsRef.current = ws;
    ws.onopen = () => {
      if (vocifyCallRef.current) reportCallStep("session-socket-open");
      if (ticketRef.current) ws.send(liveAuthMessage(ticketRef.current));
      reconnectsRef.current = 0;
      setWarning(null);
      // A new session says again if its words still do not come back.
      if (stalledRef.current.size) {
        stalledRef.current.clear();
        getDesktopBridge()?.shell.setState({ transcriptPaused: false });
      }
      setSpeaking({ you: false, them: false });
      speakingRef.current = { rep: false, prospect: false };
    };
    ws.onmessage = (event) => {
      let data: {
        type?: string;
        is_final?: boolean;
        audio_channel?: unknown;
        start?: unknown;
        end?: unknown;
        from?: unknown;
        voice?: unknown;
        active?: unknown;
        error?: unknown;
        channel?: { alternatives?: Array<{ transcript?: string }> };
      };
      try {
        data = JSON.parse(String(event.data));
      } catch {
        return;
      }
      if (data.type === "Results") {
        // Once per side and recording, in the desktop app's log: when its first words came back. A side that starts
        // late (or never) is why the other person's voice, heard by the mic, shows as the rep's.
        const side = data.audio_channel === "rep" || data.audio_channel === "prospect" ? data.audio_channel : null;
        if (side && data.channel?.alternatives?.[0]?.transcript?.trim()) minuteAudioRef.current[side === "rep" ? "repResults" : "prospectResults"] += 1;
        if (side && !firstWordsRef.current[side] && data.channel?.alternatives?.[0]?.transcript?.trim()) {
          firstWordsRef.current[side] = true;
          getDesktopBridge()?.shell.log?.("transcript-first-words", {
            side,
            secondsIntoRecording: draftRef.current ? Math.round((Date.now() - draftRef.current.startedAt) / 100) / 10 : null,
            audioSecond: typeof data.start === "number" ? data.start : null,
          });
        }
        // The other side's words go to whoever the meeting app showed speaking then.
        const speakers = speakersRef.current;
        const name =
          data.is_final && data.audio_channel === "prospect" && speakers && !speakers.timeline.isEmpty && typeof data.start === "number"
            ? speakers.timeline.name(data.start, typeof data.end === "number" ? data.end : data.start)
            : null;
        const next = applyChannelResult(transcriptRef.current, {
          text: data.channel?.alternatives?.[0]?.transcript ?? "",
          isFinal: Boolean(data.is_final),
          audioChannel: data.audio_channel,
          start: data.start,
          end: data.end,
          name,
        });
        if (next !== transcriptRef.current) updateTranscript(next);
      } else if (data.type === "Speaking") {
        const side = data.audio_channel === "rep" ? "you" : data.audio_channel === "prospect" ? "them" : null;
        if (side) {
          setSpeaking((prev) => (prev[side] === Boolean(data.active) ? prev : { ...prev, [side]: Boolean(data.active) }));
          const channel = side === "you" ? "rep" : "prospect";
          if (speakingRef.current[channel] !== Boolean(data.active)) {
            speakingRef.current = { ...speakingRef.current, [channel]: Boolean(data.active) };
            sendOverlay(transcriptRef.current);
          }
        }
      } else if (data.type === "Voice") {
        // Whose voice a line of the other side is, a moment after its text (a meeting's: a call can turn into one).
        const next = onPhoneCall() ? transcriptRef.current : applyVoice(transcriptRef.current, data.start, data.voice);
        if (next !== transcriptRef.current) updateTranscript(next);
      } else if (data.type === "ChannelReset") {
        const next = resetChannel(transcriptRef.current, data.audio_channel, data.from);
        if (next !== transcriptRef.current) updateTranscript(next);
      } else if (data.type === "TranscriptionPaused" || data.type === "Error") {
        // The audio still reaches the server; its words do not come back. Said plainly, not as the provider's error.
        if (data.type === "Error") console.warn("Live transcription error:", data.error);
        stalledRef.current.add(typeof data.audio_channel === "string" ? data.audio_channel : "all");
        setWarning(TRANSCRIPT_PAUSED);
        getDesktopBridge()?.shell.setState({ transcriptPaused: true });
      } else if (data.type === "TranscriptionResumed") {
        stalledRef.current.delete(typeof data.audio_channel === "string" ? data.audio_channel : "all");
        if (!stalledRef.current.size) {
          setWarning((current) => (current === TRANSCRIPT_PAUSED ? null : current));
          getDesktopBridge()?.shell.setState({ transcriptPaused: false });
        }
      }
    };
    ws.onclose = () => {
      if (wsRef.current !== ws || phaseRef.current !== "live") return;
      if (reconnectsRef.current >= MAX_RECONNECTS) {
        toast.error("Transcription disconnected. Saving what was captured.");
        void stopRef.current();
        return;
      }
      reconnectsRef.current += 1;
      setWarning("Reconnecting…");
      window.setTimeout(() => {
        if (phaseRef.current === "live" && wsRef.current === ws) openSocket();
      }, 1000 * reconnectsRef.current);
    };
  }, [updateTranscript, sendOverlay, onPhoneCall]);

  const drainSocket = useCallback(async () => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      await new Promise<void>((resolve) => {
        const done = () => {
          window.clearTimeout(timer);
          ws.removeEventListener("message", onMessage);
          resolve();
        };
        // The last finals arrive before EndOfTranscript; the close is only a fallback.
        const onMessage = (event: MessageEvent) => {
          if (String(event.data).includes('"EndOfTranscript"')) done();
        };
        const timer = window.setTimeout(done, DRAIN_MS);
        ws.addEventListener("message", onMessage);
        ws.addEventListener("close", done, { once: true });
        ws.send(JSON.stringify({ type: "CloseStream" }));
      });
    }
    ws?.close();
    wsRef.current = null;
  }, []);

  /** The island keeps its own clock from this, so it ticks even while WebKit throttles our timers. */
  const meetingClock = useCallback(
    () => ({
      startedAt: draftRef.current?.startedAt ?? Date.now(),
      pausedMs: pausedTotalRef.current,
      pausedAt: pausedRef.current ? pausedAtRef.current : null,
    }),
    [],
  );

  const pause = useCallback(() => {
    if (phaseRef.current !== "live" || pausedRef.current) return;
    pausedRef.current = true;
    pausedAtRef.current = Date.now();
    setPaused(true);
    if (nativeRef.current) void getDesktopBridge()?.recorder?.pause(true);
    getDesktopBridge()?.shell.setState({ paused: true, clock: meetingClock() });
  }, [meetingClock]);

  const resume = useCallback(() => {
    if (!pausedRef.current) return;
    pausedTotalRef.current += Date.now() - pausedAtRef.current;
    pausedRef.current = false;
    setPaused(false);
    healthRef.current?.restart(performance.now());
    if (nativeRef.current) void getDesktopBridge()?.recorder?.pause(false);
    getDesktopBridge()?.shell.setState({ paused: false, clock: meetingClock() });
  }, [meetingClock]);

  const showPostCall = useCallback((patch: Partial<PostCall>) => {
    const current = postCallRef.current;
    if (!current) return;
    current.state = { ...current.state, ...patch };
    getDesktopBridge()?.shell.setState({ postCall: current.state });
  }, []);

  const endPostCall = useCallback(() => {
    const current = postCallRef.current;
    if (current) {
      current.run.cancelled = true;
      window.clearTimeout(current.undoTimer);
      // Update CRM was pressed and its Undo has not run out: the write is done now instead of dropped.
      const write = current.pendingWrite;
      current.pendingWrite = undefined;
      write?.();
    }
    postCallRef.current = null;
    getDesktopBridge()?.shell.setState({ postCall: null });
  }, []);

  const memoChanged = useCallback(
    (memoId: string) => {
      queryClient.invalidateQueries({ queryKey: memoKeys.all });
      // The home's lists (to review, done today) and Today read the same calls under their own keys.
      queryClient.invalidateQueries({ queryKey: homeKeys.all });
      queryClient.invalidateQueries({ queryKey: todayKeys.all });
      queryClient.invalidateQueries({ queryKey: ["memo-followup", memoId] });
      queryClient.invalidateQueries({ queryKey: ["meeting-proposal", memoId] });
      window.dispatchEvent(new CustomEvent(MEMO_CHANGED_EVENT, { detail: { memoId } }));
    },
    [queryClient],
  );

  /** The CRM part of the card for one contact, read as Vocify's review reads it: the preview (the slow part: it reads
   * the CRM) and the lead status, which is offered on every call and whose options come from the CRM's contact fields. */
  const readCrm = useCallback((memoId: string, contactId: string | undefined) => {
    const preview = crmApi.getPreview(memoId, undefined, contactId ? { contactId } : undefined).catch(() => null) as Promise<PostCallPreview | null>;
    const leadStatus: Promise<ProposedUpdate | null> =
      contactId && hubspotConnectedRef.current
        ? crmApi
            .getSchema("contacts")
            .then((schema) => leadStatusUpdate(schema.properties) as ProposedUpdate | null)
            .catch(() => null)
        : Promise.resolve(null);
    return { preview, leadStatus };
  }, []);

  /** Shows what the call writes to the CRM for the memo's contact, once read. */
  const showCrm = useCallback(
    (
      memo: {
        status: string;
        hubspotContactId?: string | null;
        hubspotDealId?: string | null;
        crmCompanyId?: string | null;
        /** Who the call was with by its transcript: a CRM person who is clearly someone else is checked, not saved. */
        heardName?: string | null;
      },
      preview: PostCallPreview | null,
      leadStatus: ProposedUpdate | null,
    ) => {
      const current = postCallRef.current;
      if (!current) return;
      const contactId = memo.hubspotContactId || undefined;
      const proposed = withLeadStatus(preview?.proposed_updates, leadStatus);
      current.proposed = proposed;
      current.contactId = contactId;
      current.dealId = preview?.selected_deal?.deal_id || undefined;
      // The update could not be read: the card cannot show what a save would write, so it never saves blind.
      const unread = !preview && memo.status === "pending_review";
      const crm = unread
        ? { stage: "review" as const, changes: [], canApprove: false, note: "Couldn't load the update. Review it in Vocify" }
        : namesCheck(crmFor(memo, proposed), contactId ? memo.heardName : null, preview?.selected_contact?.name);
      current.crm = crm;
      showPostCall({
        ...crmForType(current.state.type?.key, crm),
        crmUrl: crm.stage === "done" ? contactUrlRef.current(contactId) : null,
        savedOn: savedOnFrom(preview),
        dealCreatable: preview?.deal_creatable === true,
        contactId: contactId ?? null,
        // Who it may have been with, the one the preview landed on first: the card's contact picker lists them.
        contacts: contactsFrom(preview?.selected_contact ? [preview.selected_contact] : [], preview?.contact_candidates ?? []),
        contactSearch: null,
      });
    },
    [showPostCall],
  );

  /**
   * After a call: follow the memo until its CRM changes are ready, then the email draft and
   * meeting proposal as they arrive. Each row only appears once it exists for this call.
   */
  const followPostCall = useCallback(
    async (memoId: string, contactName: string | null) => {
      endPostCall();
      const run = { cancelled: false };
      const state: PostCall = {
        memoId,
        contactName,
        stage: "writing",
        changes: [],
        canApprove: false,
        email: null,
        meeting: null,
        notes: false,
        crm: crmNameRef.current,
      };
      postCallRef.current = { run, state, proposed: [] };
      getDesktopBridge()?.shell.setState({ postCall: state });
      const startedAt = Date.now();
      const sleep = (attempt: number) => new Promise((resolve) => window.setTimeout(resolve, pollDelayMs(attempt)));

      let memo: Awaited<ReturnType<typeof memosApi.get>> | null = null;
      for (let attempt = 0; Date.now() - startedAt < POST_CALL_GIVE_UP_MS; attempt++) {
        await sleep(attempt);
        if (run.cancelled) return;
        memo = await memosApi.get(memoId).catch(() => null);
        if (run.cancelled) return;
        if (memo && !isProcessing(memo.status)) break;
        memo = null;
      }
      if (!memo) {
        showPostCall({ stage: "review", note: "Still writing. Open it in Vocify" });
        return;
      }

      if (isNoConversation(memo.screeningOutcome)) {
        // Nobody answered (a voicemail the screening let through): the call is logged as no answer already. The card
        // offers what a rep still does after one, the lead status (HubSpot) and a task to call again on the day they
        // pick, and writes no note. Any CRM: a rep asked for the follow-up task on no-answer calls too (2026-11-20).
        const contact = memo.hubspotContactId || undefined;
        const offer =
          contact && hubspotConnectedRef.current
            ? await crmApi
                .getSchema("contacts")
                .then((schema) => leadStatusUpdate(schema.properties) as ProposedUpdate | null)
                .catch(() => null)
            : null;
        if (run.cancelled || !postCallRef.current) return;
        if (!contact || memo.status !== "pending_review") {
          // No one to set a task on, or already saved: nothing is left for the rep here.
          endPostCall();
          getDesktopBridge()?.shell.setState({
            finish: { step: "skipped", message: noAnswerLogged(memo.source) ? "No answer. Logged as no answer." : "No answer." },
          });
          memoChanged(memoId);
          return;
        }
        postCallRef.current.contactId = contact;
        postCallRef.current.proposed = offer ? [offer] : [];
        const noAnswerCrm = crmFor({ status: memo.status, hubspotContactId: memo.hubspotContactId }, offer ? [offer] : []);
        postCallRef.current.crm = noAnswerCrm;
        showPostCall({ ...noAnswerCrm, noAnswer: true, noAnswerLogged: noAnswerLogged(memo.source), notes: false, summary: null });
        return;
      }

      const contactId = memo.hubspotContactId || undefined;
      // The CRM changes are the slow part (the preview reads the CRM). They start now, and the card
      // shows what is already known - the type, the call note, the meeting - without waiting for them.
      const crmRequest =
        memo.status === "pending_review" ? readCrm(memoId, contactId) : { preview: Promise.resolve(null), leadStatus: Promise.resolve(null) };
      const [proposal, playbook] = await Promise.all([
        api.get<{ proposal: Record<string, unknown> | null }>(`/memos/${memoId}/meeting-proposal`).catch(() => null),
        api
          .get<Parameters<typeof callTypeFrom>[0]>(`/memos/${encodeURIComponent(memoId)}/playbook`)
          .catch(() => null),
      ]);
      if (run.cancelled || !postCallRef.current) return;
      postCallRef.current.typeOrder = (playbook?.options ?? []).map((option) => option.key);
      const type = callTypeFrom(playbook, typeName);
      postCallRef.current.contactId = contactId;
      // The card stays on "writing the update" and cannot be approved until the changes below arrive.
      showPostCall({
        type,
        meeting: meetingFrom(proposal?.proposal ?? null),
        notes: Boolean(memo.extraction?.summary?.trim() || memo.userNotes?.trim()),
        summary: summaryLines(memo.extraction?.summary),
      });

      const [preview, leadStatus] = await Promise.all([crmRequest.preview, crmRequest.leadStatus]);
      if (run.cancelled || !postCallRef.current) return;
      showCrm(
        {
          status: memo.status,
          hubspotContactId: memo.hubspotContactId,
          hubspotDealId: memo.hubspotDealId,
          crmCompanyId: crmCompanyIdOf(memo.pipelineMeta),
          heardName: memo.extraction?.contactName,
        },
        preview,
        leadStatus,
      );

      // The email draft is written after the CRM changes: the card says it's on its way,
      // then shows it once it's ready.
      for (let attempt = 0; Date.now() - startedAt < POST_CALL_GIVE_UP_MS; attempt++) {
        const view = await memosApi.getFollowup(memoId).catch(() => null);
        if (run.cancelled) return;
        const email = emailFrom(view);
        if (email?.state !== postCallRef.current?.state.email?.state) showPostCall({ email });
        if (view && view.status !== "generating") return;
        await sleep(attempt);
        if (run.cancelled) return;
      }
    },
    [endPostCall, showPostCall, typeName, readCrm, showCrm],
  );


  /* ---------- the calls the rep has finished, while they go on ---------- */

  const jobsRef = useRef<AfterCallJob[]>([]);
  /** What re-runs a job that failed: sending its draft again, or following its call's memo again. */
  const retriesRef = useRef(new Map<string, () => void>());
  const setJobs = useCallback((change: (jobs: AfterCallJob[]) => AfterCallJob[]) => {
    jobsRef.current = change(jobsRef.current);
    getDesktopBridge()?.shell.setState({ background: forIsland(jobsRef.current) });
  }, []);
  /** Done for the rep: it goes from the list (and from the retries) after a moment, or at once. */
  const finishJob = useCallback(
    (id: string, afterMs = 0) => {
      const drop = () => {
        retriesRef.current.delete(id);
        setJobs((jobs) => dropJob(jobs, id));
      };
      if (afterMs > 0) window.setTimeout(drop, afterMs);
      else drop();
    },
    [setJobs],
  );
  /** A call the rep has dealt with stays reachable from the island for a while (it can be opened again), and the oldest go first. */
  const settleJob = useCallback(
    (id: string) => {
      setJobs((jobs) => {
        const next = patchJob(jobs, id, { state: "done" });
        const done = next.filter((j) => j.state === "done");
        const surplus = new Set(done.slice(0, Math.max(0, done.length - DONE_JOBS_KEPT)).map((j) => j.id));
        return surplus.size ? next.filter((j) => !surplus.has(j.id)) : next;
      });
      finishJob(id, DONE_JOB_FOR_MS);
    },
    [finishJob, setJobs],
  );
  const startJob = useCallback(
    (id: string, name: string | null, retry: () => void) => {
      retriesRef.current.set(id, retry);
      setJobs((jobs) => addJob(jobs, { id, name, state: "working", memoId: null, autoOpen: true }));
    },
    [setJobs],
  );
  const retryJob = useCallback(
    (id: string) => {
      const retry = retriesRef.current.get(id);
      if (!retry) return;
      setJobs((jobs) => patchJob(jobs, id, { state: "working" }));
      retry();
    },
    [setJobs],
  );
  const failJob = useCallback((id: string) => setJobs((jobs) => (jobs.some((j) => j.id === id) ? patchJob(jobs, id, { state: "failed" }) : jobs)), [setJobs]);

  // The island learns that this dashboard keeps the finished calls: it need not wait on a spinner after a recording.
  useEffect(() => {
    getDesktopBridge()?.shell.setState({ background: forIsland(jobsRef.current) });
  }, []);

  /** Shows a finished call's card, as it did right after the call: the memo's page, and its update in the island. */
  const openJob = useCallback(
    (id: string) => {
      const job = jobsRef.current.find((j) => j.id === id);
      if (!job?.memoId) return;
      getDesktopBridge()?.shell.setState({ finish: null });
      navigate(ROUTES.MEMO_DETAIL(job.memoId));
      void followPostCall(job.memoId, job.name);
    },
    [followPostCall, navigate],
  );

  /** Waits for the memo of a finished call to be written, then says what it needs. It opens its card by itself only while the rep has taken up nothing else. */
  const watchJob = useCallback(
    async (id: string) => {
      const startedAt = Date.now();
      let memo: Awaited<ReturnType<typeof memosApi.get>> | null = null;
      for (let attempt = 0; Date.now() - startedAt < POST_CALL_GIVE_UP_MS; attempt++) {
        const job = jobsRef.current.find((j) => j.id === id);
        if (!job?.memoId) return;
        const found = await memosApi.get(job.memoId).catch(() => null);
        if (found && !isProcessing(found.status)) {
          memo = found;
          break;
        }
        await new Promise((resolve) => window.setTimeout(resolve, pollDelayMs(attempt)));
      }
      if (!jobsRef.current.some((j) => j.id === id)) return;
      if (!memo) return failJob(id);
      const state = stateOfMemo(memo, hubspotConnectedRef.current, isNoConversation(memo.screeningOutcome));
      if (state === "failed") return failJob(id);
      setJobs((jobs) => patchJob(jobs, id, { state }));
      const job = jobsRef.current.find((j) => j.id === id);
      if (job?.autoOpen && phaseRef.current === "idle") return openJob(id);
      if (state === "done") settleJob(id);
    },
    [failJob, openJob, settleJob, setJobs],
  );
  const jobMemo = useCallback(
    (id: string, memoId: string) => {
      setJobs((jobs) => patchJob(jobs, id, { memoId }));
      void watchJob(id);
    },
    [setJobs, watchJob],
  );

  /** Sends a stopped recording without holding the next one back: the draft is on disk until it is sent, so a quit or a failure loses nothing. */
  const sendInBackground = useCallback(
    async (draft: MeetingDraft) => {
      const bridge = getDesktopBridge();
      try {
        jobMemo(draft.id, await sendDraft(draft));
      } catch {
        setPending((list) => (list.some((d) => d.id === draft.id) ? list : [...list, draft]));
        failJob(draft.id);
        const isMac = desktopPlatform() === "darwin";
        const unsent = bridge?.drafts
          ? `Couldn't send the meeting. It's saved on this ${isMac ? "Mac" : "computer"}.`
          : "Couldn't send the meeting. Retry before closing Vocify.";
        // An island that does not keep the list says it itself; one that does shows the failed line, and a recording on the way is not interrupted.
        if (phaseRef.current === "idle") bridge?.shell.setState({ finish: { step: "failed", message: unsent } });
        fail(unsent);
      }
    },
    [fail, failJob, jobMemo, sendDraft],
  );

  /** What the rep chose in the island's card. Every write goes through the same API Vocify uses. */
  const onPostCallAction = useCallback(
    async (action: { type: string; [key: string]: unknown }) => {
      // A finished call asked for from the island: its card, or another try.
      if (action.type === "openJob" && typeof action.id === "string") return openJob(action.id);
      if (action.type === "retryJob" && typeof action.id === "string") return retryJob(action.id);
      const current = postCallRef.current;
      if (!current) return;
      const { memoId } = current.state;
      // The rep has dealt with it (saved it or closed it): it is no longer waiting for them.
      if (action.type === "approve" || action.type === "dismiss") {
        const done = jobsRef.current.find((j) => j.memoId === memoId);
        if (done) settleJob(done.id);
      }
      const fail = (patch: Partial<PostCall>) => !current.run.cancelled && showPostCall(patch);

      switch (action.type) {
        case "approve": {
          if (current.state.stage !== "ready" || !current.state.canApprove) return;
          const omit = (Array.isArray(action.omit) ? action.omit : []).map(String);
          const edits = action.edits && typeof action.edits === "object" ? (action.edits as Record<string, unknown>) : null;
          // The note as the rep left it in the island; absent when they didn't touch it.
          const note = typeof action.note === "string" ? action.note : null;
          const added = newTasksFrom(action.tasks);
          // Where the rep left the call in the card's "Saved on" chips; absent when they didn't change it.
          const targets = (Array.isArray(action.targets) ? action.targets : []).filter(
            (t): t is "deal" | "company" | "contact" => t === "deal" || t === "company" || t === "contact",
          );
          const kept = current.state.changes.length - omit.filter((key) => current.state.changes.some((c) => c.key === key)).length + added.length;
          // Nothing ticked is still a save when the call has a note (Vocify's or the rep's) or a task: they go to the CRM
          // on their own. A call nobody answered has no note.
          const hasNote = Boolean(note?.trim()) || (!current.state.noAnswer && Boolean(current.state.summary?.trim()));
          // "+ New deal" ticked in the card: the call gets a deal (the company's rule still applies).
          const newDeal = action.newDeal === true;
          if (kept <= 0 && !hasNote && !newDeal) return;
          showPostCall({ stage: "applying", undoUntil: Date.now() + UNDO_MS });
          const write = async () => {
            try {
              const memo = await memosApi.get(memoId);
              const extraction = buildApproveExtraction({
                // The same record the review screen hands to buildApproveExtraction.
                memoExtraction: (memo.extraction ?? null) as unknown as Record<string, unknown> | null,
                updates: withEdits(current.proposed, edits).filter((update) => !omit.includes(proposedFieldKey(update) ?? "")),
                omittedKeys: omit,
                summary: current.state.noAnswer ? "" : note !== null ? noteMarkdown(note, memo.extraction?.summary) : memo.extraction?.summary ?? "",
                ...tasksForApprove(memo.extraction, current.proposed, omit, taskEditsFrom(action.taskEdits), added),
              });
              const result = (await memosApi.approveForContact(memoId, extraction, current.dealId, targets, newDeal)) as { deal_warning?: string | null };
              // Written: every list and page shows it, even when the card has moved on to the next call.
              memoChanged(memoId);
              if (current.run.cancelled) return;
              if (result?.deal_warning) {
                // Written, but without the deal (no default stage saved): the card says so instead of "Updated".
                showPostCall({ stage: "review", canApprove: false, undoUntil: undefined, note: "Note saved, no deal: set a default stage in Settings" });
              } else {
                showPostCall({ stage: "done", applied: kept, undoUntil: undefined, crmUrl: contactUrlRef.current(current.contactId) });
              }
            } catch {
              const crm = current.state.crm ?? "the CRM";
              fail({ stage: "review", canApprove: false, undoUntil: undefined, note: `Couldn't update ${crm}. Review it in Vocify` });
            }
          };
          current.pendingWrite = () => void write();
          current.undoTimer = window.setTimeout(() => {
            current.pendingWrite = undefined;
            void write();
          }, UNDO_MS);
          return;
        }
        case "undo":
          window.clearTimeout(current.undoTimer);
          current.pendingWrite = undefined;
          if (current.state.stage === "applying") showPostCall({ stage: "ready", undoUntil: undefined });
          return;
        case "review":
          // Vocify's memo page has the CRM review, the email and the meeting: the card hands over.
          endPostCall();
          navigate(ROUTES.MEMO_DETAIL(memoId));
          return;
        case "chooseContact":
          // A recording with no contact: the review's fields tab is where the contact is chosen.
          endPostCall();
          navigate(`${ROUTES.MEMO_DETAIL(memoId)}?tab=fields`);
          return;
        case "searchContacts": {
          // The card's contact picker: the same CRM search as the review's. Only the latest query's answer is shown.
          const query = typeof action.query === "string" ? action.query.trim() : "";
          if (current.state.stage !== "ready") return;
          if (query.length < 2) return showPostCall({ contactSearch: null });
          showPostCall({ contactSearch: { query, results: current.state.contactSearch?.results ?? [], busy: true } });
          const hits = await crmApi.searchContacts(query).catch(() => null);
          if (current.run.cancelled || postCallRef.current !== current || current.state.contactSearch?.query !== query) return;
          showPostCall({ contactSearch: { query, results: contactsFrom((hits ?? []) as ContactLike[]), busy: false } });
          return;
        }
        case "setContact": {
          // Another person picked in the card: kept on the memo (as the review keeps a pick), then the update is read
          // again for them - their fields, their deal, where the call lands - before it can be saved.
          const contactId = typeof action.contactId === "string" ? action.contactId.trim() : "";
          if (!contactId || current.state.stage !== "ready" || contactId === current.state.contactId) return;
          const picked = [...(current.state.contactSearch?.results ?? []), ...(current.state.contacts ?? [])].find((c) => c.id === contactId);
          const before = current.state;
          showPostCall({ stage: "writing", contactName: picked?.name ?? before.contactName, contactId, changes: [], canApprove: false, savedOn: [], contactSearch: null });
          try {
            await crmApi.setTarget(memoId, { contactId });
            const request = readCrm(memoId, contactId);
            const [preview, leadStatus] = await Promise.all([request.preview, request.leadStatus]);
            if (current.run.cancelled || postCallRef.current !== current) return;
            if (!preview) throw new Error("no preview");
            showCrm({ status: "pending_review", hubspotContactId: contactId }, preview, leadStatus);
            // The picker lists the person picked first, with the others still there to switch back.
            showPostCall({ contacts: contactsFrom(preview.selected_contact ? [preview.selected_contact] : [], before.contacts ?? []) });
            memoChanged(memoId);
          } catch {
            if (current.run.cancelled || postCallRef.current !== current) return;
            // Vocify's review reads it again from the memo, whichever step failed.
            showPostCall({ stage: "review", canApprove: false, changes: [], note: "Couldn't load the update for this contact. Review it in Vocify" });
          }
          return;
        }
        case "notes":
        case "openNotes":
          navigate(`${ROUTES.MEMO_DETAIL(memoId)}?tab=note`);
          return;
        case "openEmail":
          navigate(`${ROUTES.MEMO_DETAIL(memoId)}?tab=email`);
          return;
        case "skipEmail": {
          if (current.state.email?.state !== "ready") return;
          const view = await memosApi.skipFollowup(memoId).catch(() => null);
          if (!view) return;
          showPostCall({ email: emailFrom(view) });
          memoChanged(memoId);
          return;
        }
        case "unskipEmail": {
          if (current.state.email?.state !== "skipped") return;
          const view = await memosApi.skipFollowup(memoId, true).catch(() => null);
          if (!view) return;
          showPostCall({ email: emailFrom(view) });
          memoChanged(memoId);
          return;
        }
        case "addMeeting": {
          const meeting = current.state.meeting;
          if (!meeting || meeting.state !== "pending") return;
          try {
            await api.post(`/memos/${memoId}/meeting-proposal/accept`, { decision: "accept", proposal_id: meeting.proposalId });
            showPostCall({ meeting: { ...meeting, state: "added" } });
            memoChanged(memoId);
          } catch {
            fail({ meeting: { ...meeting, state: "check" } });
          }
          return;
        }
        case "setType": {
          const type = current.state.type;
          const next = type ? retypedTo(type, String(action.key ?? ""), current.typeOrder ?? []) : null;
          if (!type || !next) return;
          // The card shows the new type at once; the type goes back if Vocify can't save it.
          // Into or out of internal: the CRM part follows; otherwise it stays as it is.
          const crmChanges = current.crm && (next.key === "internal" || current.state.stage === "internal");
          const before: Partial<PostCall> = {
            type,
            ...(crmChanges ? { stage: current.state.stage, changes: current.state.changes, canApprove: current.state.canApprove, note: current.state.note } : {}),
          };
          showPostCall({ type: next, ...(crmChanges ? crmForType(next.key, current.crm!) : {}) });
          try {
            await playbooksApi.changeMemoPlaybook(memoId, next.key);
            if (current.run.cancelled) return;
            queryClient.invalidateQueries({ queryKey: ["memo-playbook", memoId] });
            memoChanged(memoId);
          } catch {
            if (current.state.type?.key === next.key) fail(before);
          }
          return;
        }
        case "dismiss":
          endPostCall();
          return;
      }
    },
    [endPostCall, memoChanged, navigate, openJob, queryClient, readCrm, retryJob, settleJob, showCrm, showPostCall],
  );
  const onPostCallActionRef = useRef(onPostCallAction);
  onPostCallActionRef.current = onPostCallAction;

  /**
   * After a Vocify call: the carrier's recording becomes the memo on the server. Wait for that
   * memo (GET /calls/{sid}), then follow it in the island like a recorded meeting.
   */
  const followCallMemo = useCallback(
    async (callSid: string) => {
      const bridge = getDesktopBridge();
      let since: number | null = null;
      for (;;) {
        const summary = (await callsApi.getCall(callSid).catch(() => null)) as CallSummary | null;
        // The memo is there (a voicemail pickup has one too, with nothing to review: its job says so): follow it.
        if (summary?.memoId) {
          jobMemo(callSid, summary.memoId);
          return;
        }
        const resolution = afterCallResolution(summary);
        if (resolution) {
          bridge?.shell.setState({
            finish:
              resolution === "no_answer"
                ? { step: "skipped", message: "No answer. Logged as no answer." }
                : { step: "failed", message: "The call failed." },
          });
          if (resolution === "no_answer") {
            setJobs((jobs) => patchJob(jobs, callSid, { state: "done" }));
            finishJob(callSid, 6000);
          } else failJob(callSid);
          return;
        }
        const next = afterCallPoll(summary, since, Date.now());
        if (!next.interval) {
          bridge?.shell.setState({
            finish: { step: "failed", message: "Still processing the call. It will show up in Vocify." },
          });
          failJob(callSid);
          return;
        }
        since = next.since;
        await new Promise((resolve) => window.setTimeout(resolve, next.interval as number));
      }
    },
    [failJob, finishJob, jobMemo, setJobs],
  );

  /**
   * The contact and deal of the call just recorded are that recording's (its draft keeps them): the next recording finds
   * its own. Said when the recording ends, before anything awaits, so a next call detected meanwhile keeps its contact.
   * The desktop's call:ended does not come when the rep stops by hand just after the call app let go of the mic, and the
   * next recording then took the previous call's person (Movertis, 2026-11-20: a call to Marc Ferré saved on Pilar
   * Torrija's deal).
   */
  const forgetCallContact = useCallback(() => {
    recordingSeqRef.current += 1;
    callContactRef.current = null;
    callRecordRef.current = null;
    getDesktopBridge()?.shell.setState({ callContact: null });
  }, []);

  const stop = useCallback(async () => {
    if (phaseRef.current !== "live") return;
    setPhase("stopping");
    pausedRef.current = false;
    setPaused(false);
    const bridge = getDesktopBridge();
    forgetCallContact();
    // The pill goes away on the click; finishing the transcript happens behind it.
    // The island keeps a spinner for the ended call until its memo is being written: say where it is.
    bridge?.shell.setState({ listening: false, liveType: null, finish: { step: "stopping" } });
    void bridge?.shell.hideOverlay();
    // Whether any of the call's sound arrived (a ring counts), before the capture and what it knows are let go.
    const callHeard = healthRef.current?.everHeard("them") ?? false;
    await releaseAudio();
    if (nativeRef.current) {
      nativeRef.current = false;
      // The Mac waits for the last words before answering.
      const finished = await bridge?.recorder?.stop();
      if (finished?.transcript) transcriptRef.current = normalizeMeetingTranscript(finished.transcript);
    } else {
      await drainSocket();
    }

    transcriptRef.current = settleMeeting(transcriptRef.current);
    const draft = currentDraft();
    draftRef.current = null;
    setContact(null);
    setOnRecord(false);
    calendarContactRef.current = null;
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const call = vocifyCallRef.current;
    if (call) {
      vocifyCallRef.current = null;
      clearNotes();
      updateTranscript(EMPTY_MEETING_TRANSCRIPT);
      setPhase("idle");
      bridge?.shell.setState({ finish: { step: "uploading" } });
      const contactName = draft?.contact?.name ?? null;
      // The previous call's card goes; this call is its own job, and the next call may start at once.
      endPostCall();
      startJob(call.callSid, contactName, () => void followCallMemo(call.callSid));
      // The live transcript is the memo, seconds after hang-up. Twilio's recording joins the same memo
      // later (playback, CRM call log). A send that got no answer is sent again (the server keeps one memo
      // per call); if it still fails, the recording makes the memo as before.
      if (draft && meetingHasSpeech(draft.transcript)) {
        const callDurationSeconds = Math.round((Date.now() - draft.startedAt) / 1000);
        try {
          const memo = await withTransientRetries(
            () =>
              memosApi.uploadTranscriptAndExtract(meetingUploadText(draft.transcript), {
                interactionKind: "call",
                sourceType: "meeting_transcript",
                speakersVerified: true,
                notes: draft.notes,
                hubspotContactId: draft.contact?.hubspotId,
                hubspotDealId: draft.record?.dealId,
                crmCompanyId: draft.record?.companyId,
                callSource: VOCIFY_CALL_SOURCE.name,
                salesMotionKey: draft.type,
                typeSource: draft.typeSource ?? "vocify",
                participants: meetingParticipants(draft.transcript),
                callSid: call.callSid,
                callDurationSeconds,
              }),
            CALL_UPLOAD_RETRY_DELAYS_MS,
          );
          reportCallStep("live-memo", { memoId: memo.id });
          queryClient.invalidateQueries({ queryKey: memoKeys.lists() });
          jobMemo(call.callSid, memo.id);
          return;
        } catch (e) {
          reportCallStep("live-memo-failed", { message: e instanceof Error ? e.message : String(e) });
        }
      }
      void followCallMemo(call.callSid);
      return;
    }
    const phoneCall = Boolean(draft) && phoneDraftRef.current === draft?.id;
    phoneDraftRef.current = null;
    // A call on the phone nobody answered: its sound came through (it rang) and the other side never spoke. When no
    // sound came through at all Vocify couldn't hear the call, which is not the same: then the rep's side is kept.
    if (draft && phoneCall && callHeard && !meetingOtherSideSpoke(draft.transcript)) {
      void bridge?.drafts?.remove(draft.id);
      clearNotes();
      updateTranscript(EMPTY_MEETING_TRANSCRIPT);
      setPhase("idle");
      bridge?.shell.setState({ finish: { step: "skipped", message: "No answer. Nothing was saved." } });
      return;
    }
    if (!draft || !meetingHasSpeech(draft.transcript)) {
      if (draft) void bridge?.drafts?.remove(draft.id);
      updateTranscript(EMPTY_MEETING_TRANSCRIPT);
      setPhase("idle");
      // Nobody spoke: a call in a call app that rang is an unanswered call (2026-11-23, Movertis: the island said
      // "Nothing was transcribed" after each one), anything else may be a muted meeting.
      const notice = silentRecordingNotice({ call: (draft?.channel ?? draft?.source?.kind) === "call", heard: callHeard });
      if (notice.step === "skipped") clearNotes();
      bridge?.shell.setState({ finish: notice });
      if (notice.step === "failed") fail(notice.message);
      return;
    }
    await bridge?.drafts?.save(draft);

    // The recording is over: the next one may start while this one is sent.
    clearNotes();
    updateTranscript(EMPTY_MEETING_TRANSCRIPT);
    setPhase("idle");
    bridge?.shell.setState({ finish: { step: "uploading" } });
    // The previous call's card goes; this one is its own job, and the next recording may start at once.
    endPostCall();
    startJob(draft.id, draft.contact?.name ?? null, () => void sendInBackground(draft));
    void sendInBackground(draft);
  }, [clearNotes, currentDraft, drainSocket, endPostCall, fail, followCallMemo, forgetCallContact, jobMemo, queryClient, releaseAudio, sendInBackground, setPhase, startJob, updateTranscript]);

  /** The rep threw the recording away from the island: it is stopped like `stop`, but nothing is kept, sent or written. */
  const discard = useCallback(async () => {
    if (phaseRef.current !== "live" || vocifyCallRef.current) return;
    setPhase("stopping");
    pausedRef.current = false;
    setPaused(false);
    const bridge = getDesktopBridge();
    forgetCallContact();
    bridge?.shell.setState({ listening: false, liveType: null, finish: null });
    void bridge?.shell.hideOverlay();
    await releaseAudio();
    if (nativeRef.current) {
      nativeRef.current = false;
      await bridge?.recorder?.stop();
    } else {
      wsRef.current?.close();
      wsRef.current = null;
    }
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const id = draftRef.current?.id;
    if (id) void bridge?.drafts?.remove(id);
    draftRef.current = null;
    phoneDraftRef.current = null;
    setContact(null);
    setOnRecord(false);
    calendarContactRef.current = null;
    clearNotes();
    updateTranscript(EMPTY_MEETING_TRANSCRIPT);
    setPhase("idle");
  }, [clearNotes, forgetCallContact, releaseAudio, setPhase, updateTranscript]);

  const start = useCallback(async (call?: VocifyCallSession, options?: { stay?: boolean; contact?: MeetingDraft["contact"] | null }) => {
    const bridge = getDesktopBridge();
    if (!bridge || phaseRef.current !== "idle") return;
    // The rep takes up the next one: what is ready from the last waits for them, it does not appear over this.
    if (jobsRef.current.some((j) => j.autoOpen)) setJobs(stopAutoOpen);
    if (!user?.id || !api.getToken()) {
      fail("Sign in to record.");
      return;
    }
    userIdRef.current = user.id;
    setError(null);
    setWarning(null);
    setPhase("starting");
    try {
      // A Vocify call already holds the mic and has the prospect's side: no system audio needed.
      if (!call) {
        const perm = await bridge.permissions.status();
        if (normalizePermissionStatus(perm.microphone) !== "authorized") {
          throw new PermissionMissing("Vocify can't use your microphone. Allow it in Settings › System, then record again.");
        }
        if (normalizePermissionStatus(perm.systemAudio) !== "authorized") {
          throw new PermissionMissing("Vocify can't hear call audio. Allow it in Settings › System, then record again.");
        }
      }

      const systemAudioError = (reason?: string) => {
        const isMac = desktopPlatform() === "darwin";
        if (reason === "needs_restart" && isMac) {
          return new PermissionMissing("Call audio is on but Vocify needs a restart. Quit (⌘Q) and reopen, then record again.");
        }
        if (!isMac) {
          return new PermissionMissing("Vocify couldn't capture call audio. Check a speaker or headset is connected, then record again.");
        }
        return new PermissionMissing("macOS didn't hand Vocify the call's audio. Follow the steps in Settings › System, then record again.");
      };

      // The live service takes no session of its own: a ticket from the API, valid for the day.
      // (A call asked for it while it rang, so this is usually instant.)
      ticketRef.current = await liveTickets.get(user.id);

      // The Mac app records natively when it can: no web audio, so nothing waits on this page.
      const recorder = call ? undefined : bridge.recorder;
      let ctx: AudioContext | null = null;
      let micStream: MediaStream | null = null;
      let pendingCallAudio: ReturnType<typeof bridge.systemAudio.start> | null = null;
      const openMic = async () => {
        const getUserMedia = (constraints: MediaStreamConstraints) => navigator.mediaDevices.getUserMedia(constraints);
        // The picked mic when it is connected; otherwise (or when it will not open) the system's default.
        const choice = micChoiceRef.current;
        const found = findChosen(micListRef.current.devices, choice);
        const mic = await (found ? openRepMic(getUserMedia, found.id).catch(() => openRepMic(getUserMedia)) : openRepMic(getUserMedia)).catch(() => {
          throw new PermissionMissing("Could not open the microphone. Check it in Settings › System.");
        });
        const track = mic.stream.getAudioTracks()[0];
        const opened = track?.getSettings().deviceId;
        const inUse = track ? micName(track.label, opened, micListRef.current) : null;
        micUseRef.current = { inUse, notice: inUse !== null && isUnusual(inUse, choice, found && found.id === opened ? found : null, loadUsual()) };
        // Allowed now: the mics have their names, and the list the island shows is complete.
        void listMics();
        micStream = mic.stream;
        micRef.current = micStream;
        micEchoRef.current = mic.echoCancellation;
        // Written to the desktop app's log, so a call's transcript says which canceller its mic had.
        reportCallStep("microphone", { native: false, echoCancellation: mic.echoCancellation });
      };
      if (recorder) {
        const started = await recorder.start({ url: liveTranscriptionWsUrl(user.id), ticket: ticketRef.current ?? undefined });
        if (!started.ok) {
          if (started.reason === "no_microphone") throw new PermissionMissing("Could not open the microphone. Check it in Settings › System.");
          throw systemAudioError(started.reason);
        }
        nativeRef.current = true;
      } else {
        nativeMicRef.current = false;
        micEchoRef.current = null;
        if (!call) {
          // Apps that capture the mic with the call (`nativeMic`) are asked to; the others, or one that could not
          // (no microphone permission yet), leave it to the page, which opens it first as before.
          const askNative = ASK_NATIVE_MIC_ON.has(desktopPlatform() ?? "") && Boolean(bridge.nativeMic);
          const startCallAudio = async () => {
            let native = await bridge.systemAudio.start({ mic: askNative });
            // Written to the desktop app's log (it keeps every "call:" line), so a refusal says why.
            reportCallStep("system-audio-start", { ok: native.ok, reason: native.reason ?? null, backend: native.backend ?? null });
            if (!native.ok && native.reason !== "permission_denied" && native.reason !== "needs_restart") {
              // The Mac's first capture after launch can outlast its wait, or meet one still letting go: once more.
              await new Promise((resolve) => window.setTimeout(resolve, 1000));
              native = await bridge.systemAudio.start({ mic: askNative });
              reportCallStep("system-audio-retry", { ok: native.ok, reason: native.reason ?? null, backend: native.backend ?? null });
            }
            // What the permission rows show next: the fix steps after a refusal while allowed, "Ready" once it works.
            if (native.ok && native.backend !== "none") reportCallAudio("worked");
            else if (!native.ok && desktopPlatform() === "darwin" && isBrokenGrant(native.reason)) reportCallAudio("failed");
            return native;
          };
          if (askNative) {
            // The mic comes with the call's audio here: the recording waits for both.
            const native = await startCallAudio();
            if (!native.ok) throw systemAudioError(native.reason);
            nativeMicRef.current = native.mic === true && Boolean(bridge.nativeMic);
            reportCallStep("microphone", { native: nativeMicRef.current });
            if (!nativeMicRef.current) {
              try {
                await openMic();
              } catch (error) {
                await bridge.systemAudio.stop();
                throw error;
              }
            }
          } else {
            // The recording goes live with the mic. The call's audio joins when the computer hands it over, which on a
            // Mac took from 0.3 s to over 20 s (2026-11-09): the rep never waits on it.
            await openMic();
            pendingCallAudio = startCallAudio();
            reportCallStep("microphone", { native: false });
          }
        }

        // Nothing here is played (every tap ends in a muted gain), so when the mic cancels everything the computer plays
        // the context renders to no device: reading the mic then does not depend on the speakers' clock. Builds whose
        // mic does not cancel everything get the context exactly as before.
        const options: AudioContextOptions & { sinkId?: { type: "none" } } = { sampleRate: LIVE_STT_SAMPLE_RATE };
        if (micEchoRef.current === "all") options.sinkId = { type: "none" };
        ctx = new AudioContext(options);
        ctxRef.current = ctx;
        if (call) reportCallStep("session-audio", { state: ctx.state });
        if (ctx.state === "suspended") await ctx.resume();
        if (call) reportCallStep("session-audio-ready", { state: ctx.state });
      }

      const startedAt = Date.now();
      const callSource = call ? VOCIFY_CALL_SOURCE : callSourceRef.current;
      // A meeting in the calendar is with the guest its invite names, not with a CRM page left open before it.
      const invited = call ? null : invitedContact();
      const callContact = call ? call.contact : invited ?? options?.contact ?? callContactRef.current;
      // The deal or company the rep has open: the call is saved there (a Vocify call keeps its own contact only). A contact
      // from the invite takes no record from a page: the page may be someone else's.
      const record = call || invited ? undefined : callRecordRef.current ?? onScreenRecord(onScreenRef.current ?? pageRef.current);
      vocifyCallRef.current = call ?? null;
      draftRef.current = {
        id: newDraftId(),
        startedAt,
        ...(callContact ? { contact: callContact } : {}),
        ...(record ? { record } : {}),
        ...(callSource ? { source: callSource } : {}),
      };
      phoneDraftRef.current = !call && phoneCallRef.current ? draftRef.current.id : null;
      // How this recording started and where its contact and deal came from, in the app's log: a wrong contact can be
      // traced to its source (2026-11-20, Movertis: two recordings started with neither said anywhere).
      reportCallStep("recording-contact", {
        by: call ? "vocify call" : phoneCallRef.current ? "phone call" : options && "contact" in options ? "island or shortcut" : "dashboard",
        contactFrom: call ? "vocify call" : invited ? "calendar" : options?.contact ? "island" : callContactRef.current ? "detected call" : "none",
        contact: callContact?.hubspotId ?? null,
        deal: record?.dealId ?? null,
        company: record?.companyId ?? null,
      });
      phoneCallRef.current = false;
      // The detected call's contact and deal are this recording's now: never the next one's.
      recordingSeqRef.current += 1;
      callContactRef.current = null;
      callRecordRef.current = null;
      contactPickedRef.current = null;
      setContactSearch(null);
      setContact(callContact);
      setOnRecord(Boolean(record));
      typeOptionsRef.current = [];
      proposalRef.current = { attempts: 0, total: 0, lastConfident: false, busy: false };
      allTypesRef.current = null;
      // Each recording starts with the company's own help: a demo buyer is picked again for each call.
      demoBuyersRef.current = [];
      demoBuyerIdRef.current = null;
      setDemoBuyerId(null);
      applyCallType(NO_CALL_TYPE);
      setCallMode(assistCallMode(callKind(draftRef.current ?? {})));
      setCallId(draftRef.current.id);
      endPostCall();
      clearNotes();
      updateTranscript(EMPTY_MEETING_TRANSCRIPT);
      firstWordsRef.current = {};
      reconnectsRef.current = 0;
      setPhase("live");
      if (!options?.stay) navigate(ROUTES.RECORD);

      const onCallAudioLost = () => {
        // The Mac already tried to restart it: the island must say so, the window may be hidden.
        setWarning("Meeting audio stopped. Your mic is still recording.");
        callAudioDiedRef.current = true;
        bridge.shell.setState({ callAudioLost: true });
      };
      if (recorder) {
        releaseAudioRef.current = [
          recorder.onTranscript((raw) => updateTranscript(normalizeMeetingTranscript(raw))),
          recorder.onLevels((next) => {
            levelRef.current = next;
            // Shown as they arrive (4 a second): the meter timer runs once a second while this window is
            // hidden, which made live help notice the prospect's pause up to a second late.
            levels.set({ you: levelStep(next.you), them: levelStep(next.them) });
          }),
          recorder.onWarning(({ text }) => setWarning(text)),
          bridge.systemAudio.onLost?.(onCallAudioLost) ?? (() => {}),
        ];
      } else if (ctx && (micStream || call || nativeMicRef.current)) {
        // A Vocify call knows who it is with; a meeting recorded here is named from the meeting app's readings.
        speakersRef.current = call ? null : { timeline: new SpeakerTimeline(), clockAt: null };
        // A Vocify call has the two sides as separate streams already; a meeting is the mic plus what the PC plays.
        // The server takes the call's echo out of the mic (it measures how late the mic hears it), so no filter here.
        echoCancelRef.current = !call;
        // What the app's raw mic sounds like once the server raises it: what the meter and the checks measure.
        const micGain = nativeMicRef.current ? new MicGain() : null;
        openSocket();
        // Only a meeting's call audio needs a permission; a Vocify call's other side is its own stream.
        healthRef.current = new AudioHealth(performance.now(), { watchCall: !call });
        let levelsSentAt = 0;
        // Each second: did the call side play any sound, did the rep speak. A call on the phone heard through the PC's
        // sound (Windows) ends when neither happens for a while (the island decides; other recordings ignore it).
        const activity = { them: false, you: false, themPeak: 0, youPeak: 0, at: performance.now() };
        const send = (channel: MeetingSpeaker) => (raw: ArrayBuffer) => {
          const side = channel === "rep" ? "you" : "them";
          const pcm = raw;
          // Measured as it will be heard (the app's raw mic raised as the server does); always sent raw.
          const heard = side === "you" && micGain ? (micGain.apply(new Int16Array(raw)).buffer as ArrayBuffer) : raw;
          // Paused: send silence so the session stays open and both channels keep one clock.
          const audio = pausedRef.current ? new ArrayBuffer(pcm.byteLength) : pcm;
          if (!pausedRef.current) {
            // What arrived, before echo removal: that can silence a mic that works.
            healthRef.current?.hear(side, new Int16Array(heard), performance.now());
            const loudest = peak(new Int16Array(heard));
            if (side === "them" ? loudest > SILENT_PEAK : loudest >= SPEAKING_PEAK) activity[side] = true;
            // The loudest sample each side had, for the app's log: what silence really measures on a rep's machine.
            if (side === "them") activity.themPeak = Math.max(activity.themPeak, loudest);
            else activity.youPeak = Math.max(activity.youPeak, loudest);
            const minute = minuteAudioRef.current;
            if (side === "them") minute.themPeak = Math.max(minute.themPeak, loudest);
            else minute.youPeak = Math.max(minute.youPeak, loudest);
            if (performance.now() - activity.at >= 1000) {
              bridge.shell.setState({ callActivity: { them: activity.them, you: activity.you, themPeak: activity.themPeak, youPeak: activity.youPeak } });
              activity.them = false;
              activity.you = false;
              activity.themPeak = 0;
              activity.youPeak = 0;
              activity.at = performance.now();
            }
            levelRef.current[side] = Math.max(levelRef.current[side] * 0.85, pcmLevel(micGain && side === "you" ? heard : pcm));
            // Pushed from the audio callbacks, not a timer: timers stall while Vocify is behind the call.
            const now = performance.now();
            if (now - levelsSentAt > 100) {
              levelsSentAt = now;
              bridge.shell.setState({ levels: { ...levelRef.current } });
            }
          }
          // The desktop app run from source keeps the raw audio, to replay real calls offline.
          if (bridge.devTrace && draftRef.current) bridge.devTrace.audio(channel === "rep" ? "mic" : "call", raw, performance.now(), draftRef.current.startedAt);
          const ws = wsRef.current;
          if (ws?.readyState === WebSocket.OPEN) {
            const sent = sentBytesRef.current;
            // The call's audio can join seconds after the mic. Its first frame is preceded by as much silence as the mic
            // has sent, so both sides keep one clock (the server lines them up by samples to take the echo out).
            const lead = !call && channel === "prospect" && sent.prospect === 0 ? sent.rep : 0;
            for (let at = 0; at < lead; at += SILENCE_CHUNK_BYTES) {
              ws.send(encodeChannelAudio("prospect", new ArrayBuffer(Math.min(SILENCE_CHUNK_BYTES, lead - at))));
            }
            ws.send(encodeChannelAudio(channel, audio));
            sent[channel] += lead + audio.byteLength;
            // The other side's audio clock starts with its first frame sent (result times count from it).
            const speakers = speakersRef.current;
            if (channel === "prospect" && speakers && speakers.clockAt === null) {
              speakers.clockAt = performance.now() - (lead / 2 / LIVE_STT_SAMPLE_RATE) * 1000;
            }
          }
        };
        /**
         * The app's own mic, or the page's when it is only digital silence for its first seconds: a mic the system
         * hands over as zeros (a permission it did not apply) would otherwise leave the rep out of the transcript.
         */
        const nativeRep = (native: NonNullable<typeof bridge.nativeMic>, audioContext: AudioContext) => {
          const toRep = send("rep");
          const startedAt = performance.now();
          let lastFrameAt = startedAt;
          let sound = false;
          let fallback: (() => void) | null = null;
          let off: (() => void) | null = native.onPcm((pcm) => {
            lastFrameAt = performance.now();
            if (!sound && peak(new Int16Array(pcm)) > SILENT_PEAK) sound = true;
            toRep(pcm);
          });
          const switchToPageMic = (reason: "silent" | "stopped") => {
            window.clearInterval(watch);
            off?.();
            off = null;
            reportCallStep("microphone", { native: false, reason });
            void openMic().then(
              () => {
                if (micStream) fallback = hookMicPcm(audioContext, micStream, toRep);
              },
              () => setWarning("Could not open the microphone. Check it in Settings › System."),
            );
          };
          // On a clock: a mic that stops sending says nothing. Only digital silence from the start, or no audio at all
          // for a while, hands the rep to the page's own mic for the rest of the recording.
          const watch = window.setInterval(() => {
            const now = performance.now();
            if (!sound && !pausedRef.current && now - startedAt > NATIVE_MIC_SILENT_MS) switchToPageMic("silent");
            else if (now - lastFrameAt > NATIVE_MIC_SILENT_MS) switchToPageMic("stopped");
          }, 500);
          return () => {
            window.clearInterval(watch);
            off?.();
            fallback?.();
          };
        };
        /** The page's mic to the rep's channel; picking another mic moves it there, the recording carries on. */
        const switchableRep = (audioContext: AudioContext, toRep: (pcm: ArrayBuffer) => void) => {
          let release = hookMicPcm(audioContext, micStream as MediaStream, toRep);
          switchMicRef.current = async () => {
            const previous = micStream;
            await openMic();
            // Picked by the rep just now: nothing left to point out.
            micUseRef.current = { ...micUseRef.current, notice: false };
            pushMic();
            if (micStream === previous) return;
            release();
            release = hookMicPcm(audioContext, micStream as MediaStream, toRep);
            previous?.getTracks().forEach((track) => track.stop());
            reportCallStep("microphone", { native: false, switched: true, echoCancellation: micEchoRef.current });
          };
          return () => {
            switchMicRef.current = null;
            release();
          };
        };
        releaseAudioRef.current = call
          ? // The call's own two sides: nothing else on the Mac reaches the prospect's channel.
            [hookMicPcm(ctx, call.streams.local, send("rep")), hookMicPcm(ctx, call.streams.remote, send("prospect"))]
          : [
              nativeMicRef.current && bridge.nativeMic ? nativeRep(bridge.nativeMic, ctx) : switchableRep(ctx, send("rep")),
              bridge.systemAudio.onPcm(send("prospect")),
              bridge.systemAudio.onLost?.(onCallAudioLost) ?? (() => {}),
              // Who the meeting app shows speaking (the desktop app reads Zoom, and Meet through the extension).
              bridge.speakers?.onSpeaking?.(({ names }) => {
                const speakers = speakersRef.current;
                if (!speakers || speakers.clockAt === null || !Array.isArray(names)) return;
                speakers.timeline.record((performance.now() - speakers.clockAt) / 1000, names);
              }) ?? (() => {}),
            ];
      }

      if (pendingCallAudio) {
        const id = draftRef.current.id;
        void pendingCallAudio.then((native) => {
          if (draftRef.current?.id !== id || phaseRef.current !== "live") {
            // Ended while the call's audio was still starting: the capture that came up late is let go.
            if (native.ok && phaseRef.current !== "starting" && phaseRef.current !== "live") void bridge.systemAudio.stop();
            return;
          }
          if (native.ok) return;
          // The recording carries on with the rep's side, as when the call's audio stops mid-call.
          setWarning("Meeting audio didn't start. Your mic is still recording.");
          callAudioDiedRef.current = true;
          bridge.shell.setState({ callAudioLost: true });
        });
      }

      elapsed.set("00:00");
      pausedRef.current = false;
      pausedTotalRef.current = 0;
      setPaused(false);
      timerRef.current = window.setInterval(() => {
        const { you, them } = levelRef.current;
        levels.set({ you: levelStep(you), them: levelStep(them) });
        levelRef.current = { you: you * 0.6, them: them * 0.6 };
        const health = healthRef.current;
        if (health && !micHeardRef.current && health.everHeard("you")) {
          micHeardRef.current = true;
          // The mic that heard the rep is the usual one: a recording that starts on another says so.
          if (micUseRef.current.inUse && !nativeMicRef.current) saveUsual(micUseRef.current.inUse);
          reportMicSilent(false);
        }
        if (health && !pausedRef.current) {
          const issue = health.issue(performance.now());
          if (issue !== audioIssueRef.current) {
            audioIssueRef.current = issue;
            setAudioIssue(issue);
            // Remembered for Settings: the mic row says it went silent until it sends sound again.
            if (issue === "mic") reportMicSilent(true);
            // The island stays on it until the audio is back: the window may be hidden behind the call.
            bridge.shell.setState({ micSilent: issue === "mic", callAudioLost: issue === "call" || callAudioDiedRef.current });
          }
        }
        // Computed every tick from the wall clock, so a throttled timer never shows a stale time.
        const now = Date.now();
        const held = pausedTotalRef.current + (pausedRef.current ? now - pausedAtRef.current : 0);
        elapsed.set(formatElapsed(now - startedAt - held));
        // Words waiting to stop changing appear on time even when nothing new arrives.
        if (steadyRef.current.waiting()) sendOverlay(transcriptRef.current);
      }, 125);
      stalledRef.current.clear();
      bridge.shell.setState({
        listening: true,
        callAudioLost: false,
        transcriptPaused: false,
        micSilent: false,
        paused: false,
        clock: meetingClock(),
        levels: { you: 0, them: 0 },
        lastLine: "",
        overlay: meetingOverlay(EMPTY_MEETING_TRANSCRIPT),
      });
      // The island now holds no turns: the next overlay follows from there.
      overlayFeedRef.current.reset();
      await bridge.shell.showOverlay();
      // The island offers the company's call types, starting from Vocify's free guess
      // (the last conversation with this contact, else the routing rule).
      void playbooksApi
        .list()
        .then(async (list) => {
          if (phaseRef.current !== "live") return;
          allTypesRef.current = { options: typeOptions(list, t.product.interactions.internal, (key) => typeName(key)), payload: list };
          typeOptionsRef.current = optionsForCall();
          applyCallType(callTypeRef.current);
          await guessCallType();
        })
        .catch(() => {});
      // The company's switched-on demo buyers, offered in the same menu (none for most companies: no section).
      void api
        .get<{ buyers: DemoBuyerOption[] }>("/demo/buyers?active=true")
        .then(({ buyers }) => {
          if (phaseRef.current !== "live" || !buyers?.length) return;
          demoBuyersRef.current = buyers.map(({ id, name, prospect }) => ({ id, name, prospect: prospect ?? null }));
          applyCallType(callTypeRef.current);
        })
        .catch(() => {});
    } catch (e) {
      if (call) reportCallStep("session-failed", { message: e instanceof Error ? e.message : String(e) });
      draftRef.current = null;
      vocifyCallRef.current = null;
      if (nativeRef.current) {
        nativeRef.current = false;
        await bridge.recorder?.stop();
      }
      await releaseAudio();
      wsRef.current?.close();
      wsRef.current = null;
      setPhase("idle");
      fail(e instanceof Error && e.message ? e.message : "Could not start recording.", e instanceof PermissionMissing);
      // A start from the notch island happens with Vocify in the background: bring the error forward.
      void bridge.shell.hideOverlay();
      bridge.shell.command("show");
    }
  }, [applyCallType, clearNotes, elapsed, endPostCall, fail, invitedContact, levels, listMics, meetingClock, navigate, openSocket, pushMic, releaseAudio, sendOverlay, setJobs, setPhase, t, typeName, updateTranscript, user?.id]);

  /** Sends every unsent meeting; the ones that fail again stay pending. */
  const sendAll = useCallback(
    async (drafts: MeetingDraft[]) => {
      const sent: string[] = [];
      const failed: MeetingDraft[] = [];
      for (const draft of drafts) {
        try {
          sent.push(await sendDraft(draft));
        } catch {
          failed.push(draft);
        }
      }
      setPending(failed);
      return { sent, failed };
    },
    [sendDraft],
  );

  const retryPending = useCallback(async () => {
    if (!pending.length) return;
    setError(null);
    const { sent, failed } = await sendAll(pending);
    // What went out is no longer a failed line in the island.
    const stillFailed = new Set(failed.map((d) => d.id));
    pending.filter((d) => !stillFailed.has(d.id)).forEach((d) => finishJob(d.id));
    if (failed.length) {
      fail("Still couldn't send. Check your connection and retry.");
      return;
    }
    navigate(sent.length === 1 ? ROUTES.MEMO_DETAIL(sent[0]) : ROUTES.MEMOS);
  }, [fail, finishJob, navigate, pending, sendAll]);

  // Meetings left behind by a quit, crash or failed send go out on their own.
  useEffect(() => {
    const drafts = getDesktopBridge()?.drafts;
    if (!drafts || !user?.id || recoveredForRef.current === user.id) return;
    recoveredForRef.current = user.id;
    void (async () => {
      const stored = (await drafts.list()) ?? [];
      const live = draftRef.current?.id;
      const { send, discard } = sortDrafts(stored.filter((d) => (d as MeetingDraft)?.id !== live), user.id);
      discard.forEach((draft) => void drafts.remove(draft.id));
      if (!send.length) return;
      const { sent, failed } = await sendAll(send);
      if (sent.length) {
        toast.success(
          sent.length === 1
            ? `Meeting from ${meetingStartedLabel(send[0])} sent for review`
            : `${sent.length} unsent meetings sent for review`,
          {
            action: {
              label: "Review",
              onClick: () => navigate(sent.length === 1 ? ROUTES.MEMO_DETAIL(sent[0]) : ROUTES.MEMOS),
            },
          },
        );
      }
      if (failed.length) {
        const isMac = desktopPlatform() === "darwin";
        setError(`Couldn't send the meeting. It's saved on this ${isMac ? "Mac" : "computer"}.`);
      }
    })();
  }, [navigate, sendAll, user?.id]);

  // The mics the island and the app's menu list, kept current as they come and go; a pick moves a live recording onto it.
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge) return;
    void listMics();
    const onDevices = () => void listMics();
    navigator.mediaDevices?.addEventListener?.("devicechange", onDevices);
    const off = bridge.microphones?.onChoose((choice) => {
      const picked = choice && typeof choice.id === "string" && typeof choice.label === "string" ? { id: choice.id, label: choice.label } : null;
      micChoiceRef.current = picked;
      saveChoice(picked);
      micUseRef.current = { ...micUseRef.current, notice: false };
      pushMic();
      void switchMicRef.current?.().catch(() => setWarning("Could not open that microphone. Your recording carries on with the one before."));
    });
    return () => {
      navigator.mediaDevices?.removeEventListener?.("devicechange", onDevices);
      off?.();
    };
  }, [listMics, pushMic]);

  startRef.current = start;
  pauseRef.current = pause;
  resumeRef.current = resume;
  stopRef.current = stop;
  discardRef.current = discard;

  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge) return;
    return bridge.shell.onCommand((name) => {
      // The island's rename / merge / move of the other side's voices.
      const voiceAction = parseVoiceCommand(name);
      if (voiceAction) {
        changeVoicesRef.current(voiceAction);
        return;
      }
      // Who the recording is with, searched for and picked in the island.
      if (name.startsWith(CONTACT_COMMAND)) {
        void contactCommandRef.current(name.slice(CONTACT_COMMAND.length));
        return;
      }
      const current = phaseRef.current;
      if (isCallUp(callEngine.getState())) {
        // During a Vocify call the island's Stop hangs up; nothing else may start a second recording.
        if (name === "stop") callEngine.hangup();
        return;
      }
      if (name === "discard") {
        void discardRef.current();
      } else if (name === "stop" || (name === "toggle" && current === "live")) {
        void stopRef.current();
      } else if (name === "listen" || (name === "toggle" && current === "idle")) {
        navigate(ROUTES.RECORD);
        // Record on the island's offer is with the contact it shows, unless a call was detected.
        void startRef.current(undefined, { contact: islandRecordContact(callContactRef.current, onScreenRef.current ?? pageRef.current) });
      } else if (name === "pause") {
        pauseRef.current();
      } else if (name === "resume") {
        resumeRef.current();
      }
    });
  }, [navigate]);

  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.shell.onPostCallAction) return;
    return bridge.shell.onPostCallAction((action) => void onPostCallActionRef.current(action));
  }, []);

  // The island detected a call: name the CRM contact on screen for its call menu.
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.crm) return;
    const lookups = latestOnly();
    return bridge.crm.onCallPages(({ urls }) => {
      const ticket = lookups.next();
      if (!api.getToken()) return;
      // The call this lookup is for: its answer goes to that call only, never to a later one.
      const asked = { seq: recordingSeqRef.current, draftId: draftRef.current?.id ?? null };
      api
        .post<CallPreview>("/live-calls/preview", { page_urls: urls })
        .then((preview) => {
          if (!lookups.isLatest(ticket)) return;
          const draft = draftRef.current;
          const target = lookupTarget(asked, { seq: recordingSeqRef.current, draftId: draft?.id ?? null });
          // A contact (a HubSpot contact or a Pipedrive person) and the deal or company on screen. A meeting in the
          // calendar is with its invite's guest: the page is not even read for it.
          const invited = invitedContact();
          const found = invited ?? detectedCallContact(preview);
          const record = onScreenRecord(preview) ?? null;
          reportCallStep("call-lookup", { target, contact: found?.hubspotId ?? null, deal: record?.dealId ?? null });
          if (target === "drop") return;
          bridge.shell.setState({ callContact: invited ? (invited.name ? { name: invited.name } : null) : islandCallContact(preview) });
          if (target === "offer") {
            // The call on offer: the next recording takes it.
            callContactRef.current = found;
            callRecordRef.current = invited ? null : record;
            return;
          }
          // The recording it was asked for (or Record was pressed before the page was read): it takes what it lacks,
          // unless the rep already said who it is with.
          if (draft && contactPickedRef.current === draft.id) return;
          if (draft && !draft.contact && found) {
            draft.contact = found;
            setContact(found);
          }
          if (draft && !draft.record && record && !invited) {
            draft.record = record;
            setOnRecord(true);
          }
        })
        .catch(() => {
          // No name: the island keeps showing the app.
        });
    });
  }, [invitedContact]);

  // The call ended: its contact must not stick to the next one.
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.crm?.onCallEnded) return;
    return bridge.crm.onCallEnded(() => {
      callContactRef.current = null;
      callRecordRef.current = null;
      callSourceRef.current = null;
      phoneCallRef.current = false;
      bridge.shell.setState({ callContact: null });
    });
  }, []);

  /** The rep picked the call's type, in the island or in the compact window. */
  const pickCallType = useCallback(
    (key: string | null) => {
      if (!draftRef.current) return;
      applyCallType(withPick(callTypeRef.current, key || null));
    },
    [applyCallType],
  );

  /** The rep switched channel (types by channel), in the island or in the compact window: the types, the proposals and
   * live help follow it. A Vocify call is a call by construction and never switches. */
  const pickChannel = useCallback(
    (kind: "call" | "meeting") => {
      const draft = draftRef.current;
      const all = allTypesRef.current;
      if (!draft || !all || !byChannel(all.payload) || vocifyCallRef.current) return;
      if (!LIVE_CHANNELS.includes(kind) || callKind(draft) === kind) return;
      draft.channel = kind;
      tellVoices();
      typeOptionsRef.current = optionsForCall();
      proposalRef.current.attempts = 0;
      proposalRef.current.lastConfident = false;
      setCallMode(assistCallMode(kind));
      const next = withChannelTypes(callTypeRef.current, typeOptionsRef.current.map((option) => option.key));
      applyCallType(next);
      scheduleSave();
      if (!next.rep && !next.vocify) void guessCallType();
    },
    [applyCallType, guessCallType, optionsForCall, scheduleSave, tellVoices],
  );
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.shell.onCallChannel) return;
    return bridge.shell.onCallChannel(({ kind }) => pickChannel(kind));
  }, [pickChannel]);

  /** A type picked under a channel's heading: the channel switches first (its types and proposals), then the type is the
   * rep's own pick. The island sends the channel with the type; an island that does not know the field sends the key alone. */
  const pickCallTypeIn = useCallback(
    (key: string | null, channel?: "call" | "meeting") => {
      if (channel) pickChannel(channel);
      pickCallType(key);
    },
    [pickChannel, pickCallType],
  );
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.shell.onCallType) return;
    return bridge.shell.onCallType(({ key, channel }) => pickCallTypeIn(key, channel));
  }, [pickCallTypeIn]);

  /** The demo buyer picked in the island for this call (null: the company's own help). Only one that is offered. */
  const pickDemoBuyer = useCallback(
    (key: string | null) => {
      const next = key && demoBuyersRef.current.some((buyer) => buyer.id === key) ? key : null;
      if (next === demoBuyerIdRef.current) return;
      demoBuyerIdRef.current = next;
      setDemoBuyerId(next);
      applyCallType(callTypeRef.current);
    },
    [applyCallType],
  );
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.shell.onCallProfile) return;
    return bridge.shell.onCallProfile(({ key }) => pickDemoBuyer(key));
  }, [pickDemoBuyer]);

  // Where the call happens; a recording that already started without it picks it up.
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.crm?.onCallSource) return;
    return bridge.crm.onCallSource((source) => {
      callSourceRef.current = source;
      // The call is in an app that is no meeting (named after Record was pressed, or after the call was offered): the
      // calendar's guest it was given was a guess, and goes. The rep's own pick stays.
      if (!mayBeCalendarMeeting(source) && calendarContactRef.current) {
        const guessed = calendarContactRef.current;
        calendarContactRef.current = null;
        if (callContactRef.current?.hubspotId === guessed) callContactRef.current = null;
        const draft = draftRef.current;
        if (draft?.contact?.hubspotId === guessed && contactPickedRef.current !== draft.id) {
          delete draft.contact;
          setContact(null);
          reportCallStep("recording-contact", { by: "call app", contactFrom: "none", contact: null, deal: draft.record?.dealId ?? null, company: draft.record?.companyId ?? null });
        }
      }
      if (source && draftRef.current && !draftRef.current.source) {
        draftRef.current.source = source;
        setCallMode(assistCallMode(callKind(draftRef.current)));
      }
      tellVoices();
    });
  }, [tellVoices]);

  // Leaving the dashboard mid-meeting (e.g. signing out) keeps the transcript on disk.
  useEffect(
    () => () => {
      saveDraftNow();
      draftRef.current = null;
      phaseRef.current = "idle";
      void releaseAudio();
      if (nativeRef.current) {
        nativeRef.current = false;
        void getDesktopBridge()?.recorder?.stop();
      }
      wsRef.current?.close();
      wsRef.current = null;
      const bridge = getDesktopBridge();
      bridge?.shell.setState({ listening: false, liveType: null });
      void bridge?.shell.hideOverlay();
    },
    [releaseAudio, saveDraftNow],
  );

  // Rows keep their objects while they do not change, so the transcript only draws the rows that changed.
  // The rep's own side in a meeting: the company's members and the colleagues the invite lists. A voice named as one of them
  // (by the meeting app or by the rep) is the rep's side: the live help never answers it (meeting-team.ts).
  const members = useQuery({
    queryKey: ["desktop-team-names", user?.id ?? null],
    queryFn: async () => (await companyApi.listMembers()).members.flatMap((m) => (m.fullName?.trim() ? [m.fullName.trim()] : [])),
    enabled: available && Boolean(user),
    staleTime: 10 * 60_000,
    retry: false,
  });
  const memberNames = members.data;
  const team = useMemo<TeamSide>(() => {
    if (phase !== "live" || callMode !== "meeting" || vocifyCallRef.current) return NO_TEAM;
    const sides = meetingSidesNow();
    return teamSide([...(memberNames ?? []), ...sides.team], sides.guests, user?.fullName ?? null);
  }, [phase, callMode, memberNames, user?.fullName]);
  const teamRef = useRef(team);
  teamRef.current = team;

  // ---- who the recording is with, changed from the island while it records ----
  // The people to offer before any search: who it is with now, then the invite's guests found in the CRM.
  const crmGuests = useMemo(() => (phase === "live" && !vocifyCallRef.current ? meetingCrmGuestsNow() : []), [phase]);
  const candidates = useMemo<PostCallContact[]>(() => {
    const list: PostCallContact[] = [];
    const add = (id: string, name: string | null) => {
      if (name && !list.some((c) => c.id === id)) list.push({ id, name, detail: null });
    };
    if (contact) add(contact.hubspotId, contact.name);
    for (const guest of crmGuests) add(guest.hubspotId, guest.name);
    return list;
  }, [contact, crmGuests]);
  const candidatesRef = useRef(candidates);
  candidatesRef.current = candidates;
  const contactSearchRef = useRef(contactSearch);
  contactSearchRef.current = contactSearch;
  const contactQueryRef = useRef("");
  /** The island's `contact:{...}`: a CRM search (only the latest query's answer is shown), or the one picked (null: nobody). */
  const contactCommand = async (raw: string) => {
    let command: { op?: unknown; query?: unknown; contactId?: unknown };
    try {
      command = JSON.parse(raw);
    } catch {
      return;
    }
    const draft = draftRef.current;
    if (!draft || phaseRef.current !== "live" || !command || typeof command !== "object") return;
    if (command.op === "search") {
      const query = typeof command.query === "string" ? command.query.trim().slice(0, 100) : "";
      contactQueryRef.current = query;
      if (query.length < 2) return setContactSearch(null);
      setContactSearch((before) => ({ query, results: before?.results ?? [], busy: true }));
      const hits = await crmApi.searchContacts(query).catch(() => null);
      if (contactQueryRef.current !== query || draftRef.current !== draft) return;
      setContactSearch({ query, results: contactsFrom((hits ?? []) as ContactLike[]), busy: false });
      return;
    }
    if (command.op !== "set") return;
    const id = typeof command.contactId === "string" && command.contactId.trim() ? command.contactId.trim() : null;
    // Only someone the island offered: an id it never showed is not a pick.
    const picked = id ? [...(contactSearchRef.current?.results ?? []), ...candidatesRef.current].find((c) => c.id === id) : null;
    if (id && !picked) return;
    const next = picked ? { hubspotId: picked.id, name: picked.name } : null;
    const before = draft.contact?.hubspotId ?? null;
    contactPickedRef.current = draft.id;
    contactQueryRef.current = "";
    setContactSearch(null);
    if (before === (next?.hubspotId ?? null)) return;
    if (next) draft.contact = next;
    else delete draft.contact;
    // The deal or company came with the old contact (a page that was open): it is not this person's.
    delete draft.record;
    setContact(next);
    setOnRecord(false);
    reportCallStep("recording-contact", { by: "island pick", contactFrom: "rep", contact: next?.hubspotId ?? null, deal: null, company: null });
  };
  const contactCommandRef = useRef(contactCommand);
  contactCommandRef.current = contactCommand;
  // The island offers it while recording with a CRM connected (a Vocify call is to a known contact: nothing to change).
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge) return;
    const offer = phase === "live" && Boolean(connected) && !vocifyCallRef.current;
    bridge.shell.setState({ recordingContact: offer ? { id: contact?.hubspotId ?? null, record: onRecord, contacts: candidates, search: contactSearch } : null });
  }, [phase, connected, contact, onRecord, candidates, contactSearch]);
  const turnRowsRef = useRef(new RowMemo<MeetingDisplayTurn, MeetingDisplayTurn>());
  const turns = useMemo(
    () => turnRowsRef.current.update(meetingRows(transcript), `${language}|${team.key}`, (turn) => withTeam({ ...turn, label: meetingLabelIn(turn.label, language) }, team)),
    [transcript, language, team],
  );
  // Keyed by what the voices are, not the transcript: an interim leaves the voice rows (and the rows drawn from them) as they were.
  const { segments, voiceNames } = transcript;
  const voices = useMemo(
    () => meetingVoices({ segments, voiceNames, interims: {} }).map((voice) => ({ ...voice, label: meetingLabelIn(voice.label, language) ?? voice.label })),
    [segments, voiceNames, language],
  );
  const hasVoices = voices.length > 0;
  const people = useMemo(() => (hasVoices && callMode === "meeting" && !vocifyCallRef.current ? meetingPeopleNow() : []), [hasVoices, callMode]);

  // The rep renames a voice, merges two or moves a paragraph: seen at once, and the backend learns from merges and moves.
  const changeVoices = useCallback(
    (action: VoiceAction) => {
      const next = applyVoiceAction(transcriptRef.current, action);
      if (next !== transcriptRef.current) updateTranscript(next);
      const message = voiceMessage(action);
      const ws = wsRef.current;
      if (message && ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
    },
    [updateTranscript],
  );
  const changeVoicesRef = useRef(changeVoices);
  changeVoicesRef.current = changeVoices;

  // The words the proposal has to read: counted when a line settles (a final), not on every interim.
  const settledWords = useMemo(
    () => proposalWords(meetingRows({ segments, voiceNames, interims: {} }), language),
    [segments, voiceNames, language],
  );

  // One model proposal once the conversation says enough, a second only if it was unsure.
  useEffect(() => {
    // Only Interna offered (a channel with no types): nothing to propose, and no proposal spent.
    if (phase !== "live" || !typeOptionsRef.current.some((option) => option.key !== "internal")) return;
    const state = proposalRef.current;
    // Running on the preparation is not a guess to correct: only the rep changes it.
    if (callTypeRef.current.vocify === PREP_KEY) return;
    const picked = Boolean(callTypeRef.current.rep);
    if (state.busy || !proposalDue({ words: settledWords, attempts: state.attempts, picked, lastConfident: state.lastConfident, total: state.total })) return;
    const lines = proposalLines(meetingDisplayTurns(transcriptRef.current), languageRef.current);
    state.busy = true;
    state.attempts += 1;
    state.total += 1;
    const draft = draftRef.current;
    const kind = callKind(draft ?? {});
    void api
      .post<{ type: string | null; confident: boolean }>("/copilot/call-type/propose", {
        transcript_window: lines.join("\n").slice(-6000),
        options: typeOptionsRef.current,
        interaction_kind: kind,
      })
      .then((proposal) => {
        // A proposal for the channel the call had before a switch is dropped.
        if (phaseRef.current !== "live" || draftRef.current !== draft || callKind(draftRef.current ?? {}) !== kind) return;
        state.lastConfident = proposal.confident;
        if (proposal.type) applyCallType(withProposal(callTypeRef.current, proposal.type));
      })
      .catch(() => {})
      .finally(() => {
        state.busy = false;
      });
  }, [phase, settledWords, applyCallType, callType]);

  // The contact's preparation: offered first in the island's type menu and, unless the rep picked a type, the one the call
  // runs on. Read again when the contact changes (a pick in the island, the page read late).
  const contactId = contact?.hubspotId ?? null;
  useEffect(() => {
    if (phase !== "live") return;
    let gone = false;
    const settle = (next: { id: string; name: string; motionKey: string | null } | null) => {
      if (gone) return;
      prepRef.current = next;
      setPrep(next);
      typeOptionsRef.current = optionsForCall();
      const now = callTypeRef.current;
      if (next && !now.rep) applyCallType(withProposal(now, PREP_KEY));
      else if (!next && (now.vocify === PREP_KEY || now.rep === PREP_KEY)) {
        applyCallType({ vocify: null, rep: now.rep === PREP_KEY ? null : now.rep });
        void guessCallType();
      } else applyCallType(now);
    };
    if (!contactId) {
      settle(null);
      return;
    }
    void prepsApi
      .forContact(contactId)
      .then(({ prep: found }) => settle(found ? { id: found.id, name: found.name || found.contact?.name || "", motionKey: found.motion_key } : null))
      .catch(() => settle(null));
    return () => {
      gone = true;
    };
  }, [phase, contactId, optionsForCall, applyCallType, guessCallType]);

  const shownCallType = useMemo(() => callTypeShown(callType), [callType]);
  // Separate entry points, so a click handler's event is never taken for a call session.
  const startMeeting = useCallback(() => start(), [start]);
  const startHere = useCallback(async () => {
    await start(undefined, { stay: true });
    return phaseRef.current === "live";
  }, [start]);
  const startCall = useCallback((session: VocifyCallSession) => start(session), [start]);
  const followCall = useCallback(
    (callSid: string, contactName: string | null) => {
      getDesktopBridge()?.shell.setState({ finish: { step: "uploading" } });
      startJob(callSid, contactName, () => void followCallMemo(callSid));
      void followCallMemo(callSid);
    },
    [followCallMemo, startJob],
  );

  const expectPhoneCall = useCallback((call: { contact: MeetingDraft["contact"] | null; source: CallSourceInfo } | null) => {
    callContactRef.current = call?.contact ?? null;
    callSourceRef.current = call?.source ?? null;
    phoneCallRef.current = call !== null;
    getDesktopBridge()?.shell.setState({ callContact: call?.contact?.name ? { name: call.contact.name } : null });
  }, []);

  const offerOnScreen = useCallback((preview: CallPreview | null) => {
    onScreenRef.current = preview;
  }, []);
  const notePage = useCallback((preview: CallPreview | null) => {
    pageRef.current = preview;
  }, []);

  const value = useMemo<DesktopMeeting>(
    () => ({
      available,
      phase,
      elapsed,
      paused,
      pause,
      resume,
      levels,
      speaking,
      audioIssue,
      error,
      warning,
      turns,
      voices,
      people,
      changeVoices,
      notes,
      setNotes,
      pending,
      savedOnDevice,
      contact,
      prep,
      callType: shownCallType,
      callMode,
      callId,
      typeMenu,
      demoBuyerId,
      pickCallType: pickCallTypeIn,
      pickChannel,
      start: startMeeting,
      startHere,
      startCall,
      followCall,
      expectPhoneCall,
      offerOnScreen,
      notePage,
      stop,
      retryPending,
    }),
    [available, phase, elapsed, paused, pause, resume, levels, speaking, audioIssue, error, warning, turns, voices, people, changeVoices, notes, setNotes, pending, savedOnDevice, contact, prep, shownCallType, callMode, callId, typeMenu, demoBuyerId, pickCallTypeIn, pickChannel, startMeeting, startHere, startCall, followCall, expectPhoneCall, offerOnScreen, notePage, stop, retryPending],
  );

  return <DesktopMeetingContext.Provider value={value}>{children}</DesktopMeetingContext.Provider>;
}

/** A recording is on (desktop app only): a Vocify call must not start on top of it. Safe outside the provider. */
export function useRecordingBusy(): boolean {
  const ctx = useContext(DesktopMeetingContext);
  return Boolean(ctx && ctx.phase !== "idle");
}

export function useDesktopMeeting(): DesktopMeeting {
  const ctx = useContext(DesktopMeetingContext);
  if (!ctx) throw new Error("useDesktopMeeting must be used inside DesktopMeetingProvider");
  return ctx;
}
