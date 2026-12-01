import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { playbooksApi } from "@/features/playbooks/api";
import { fieldValuesKey } from "@/features/playbooks/keys";
import { prepForContactKey, prepsApi } from "@/features/preps/api";
import { getDesktopBridge } from "@/lib/desktop-host";
import type { LiveValue, MeetingLevels } from "@/lib/meeting-levels";
import { useIntegrations } from "@/features/integrations/hooks/useIntegrations";
import { api } from "@/shared/lib/api-client";
import { assistTurn, BACKSTOP_MS, earlyOutcome, SPEAKING_NET_MS, supersedesReading, turnCheck, unfinishedPlan, withWindow, type AssistTurn } from "@/lib/live-assist";
import {
  buildCardReading,
  clockSeconds,
  buildReading,
  clearProgressCursor,
  contactBrief,
  contactContext,
  liveBrainPayload,
  nextAsk,
  longTurnDue,
  OFFLINE_AFTER,
  playbookView,
  pointSays,
  repReadingDue,
  repWords,
  resetForType,
  spottedDraft,
  streamedPoints,
  toWireTurns,
  turnObjection,
  turnsUpTo,
  type LiveBrainAsks,
  type LiveDraft,
  type LiveReason,
  type ReadMark,
  type ReadingCall,
  type ReadingTarget,
  withPrepUnknowns,
} from "@/lib/live-brain";
import type { MeetingDisplayTurn, RowList } from "@/lib/meeting-transcript";
import { applyPoints, applyProgress, applyRewrite, dismissPoint, emptyLiveState, tick, untick } from "../../../../shared/live-call/state.js";
import { createReader } from "../../../../shared/live-call/reader.js";
import { EVENTS_PER_REQUEST, LiveBrainError, pointsResult, postEvents, readCard, readSlow, streamPoints, type LiveUiEvent } from "./liveBrainApi";
import { useProspectPause } from "./useLiveAssist";
import { readTurn } from "./sources";

/** How the island's push is throttled: a change waits at most this long (many tokens make one push). */
const PUSH_MS = 250;
/** UI events wait at most this long before they are sent together. */
const EVENTS_MS = 5000;
/** The UI events the backend logs (contract §2.4); anything else the island sends is not ours to log. */
const EVENT_KINDS = new Set([
  "shown", "dismissed", "reopened", "rewrite", "ask_step", "tick", "untick", "responder", "bubble",
  "open_recap", "open_steps", "open_brief", "marker_shown", "marker_seen", "early_kept", "early_dropped", "superseded",
  "held_speaking", "held_net",
]);
const POINT_EVENTS = new Set(["shown", "dismissed", "reopened", "rewrite"]);
const STEP_EVENTS = new Set(["ask_step", "tick", "untick"]);

export type LiveBrainCall = {
  callId?: string | null;
  contactId?: string | null;
  /** The demo buyer the rep picked for this call in the island (none: the company's own help). */
  demoBuyerId?: string | null;
  /** The contact's name as the CRM has it: the island's contact button. */
  contactName?: string | null;
  callMode?: "softphone" | "meeting";
  typeKey?: string | null;
  /** The call runs on the contact's preparation: its milestones are the steps. */
  prepActive?: boolean;
  /** The type's name as the rep sees it. */
  typeLabel?: string | null;
  /** Each side's audio level (0–1): when theirs goes quiet is when they may have finished. */
  levels?: MeetingLevels;
  /** The meeting's timer ("12:04"), read when a strategic card is asked for: when it appears. */
  elapsed?: LiveValue<string>;
};

/** `early`: asked for while the turn check still said "still going"; its card is held until it is known they stopped. */
type Early = { key: string; turnKey: string; length: number; again: () => void };
type Spec = { reason: LiveReason; mark: ReadMark; typeChanged?: boolean; objection?: string | null; turnId?: string | null; early?: Early };
type Kind = "step" | "data" | "goal";
type ResultPoint = { id: string };

const NO_ASKS: LiveBrainAsks = { responder: null, recap: null, step: null, rewrite: null };

/**
 * The live call assistant on the dashboard (spec 2026-10-16-live-call-assistant-design.md): holds the LiveState, reads at
 * the spec's checkpoints, merges what comes back with shared/live-call/state.js, and pushes the state to the island.
 * Only runs behind the company flag; with it off nothing here is active and today's live help (useLiveAssist) is.
 *
 * `enabled`: the flag, live help on, the call recording and not paused. `flag`: only the flag (the island is told when help is off).
 * `sayView`: the company flag LIVE_SAY_VIEW_ENABLED: the island draws "Qué decir" and the brain may suggest going deeper.
 * `card`: the company flag LIVE_CARD_ENABLED (pilot, with "Qué decir"): the automatic readings go to the strategic card, ONE
 * card or nothing (backend services/copilot/live_card.py); Responder and the rep's other asks stay with the points producer.
 */
export function useLiveBrain(
  turns: RowList<MeetingDisplayTurn>,
  opts: { flag: boolean; enabled: boolean; helpOn: boolean; sayView?: boolean; card?: boolean },
  call: LiveBrainCall = {},
) {
  const { flag, enabled, helpOn } = opts;
  const sayView = Boolean(opts.sayView);
  const cardMode = sayView && Boolean(opts.card);
  const callId = call.callId ?? null;
  const active = flag && enabled && Boolean(callId);

  const stateRef = useRef(emptyLiveState(callId ?? ""));
  const [state, setViewState] = useState(stateRef.current);
  const [drafts, setDrafts] = useState<LiveDraft[]>([]);
  /** What the turn check just spotted (a question, an objection): its card shows at once and the brain writes into it. */
  const [spotted, setSpotted] = useState<LiveDraft | null>(null);
  const [reading, setReading] = useState({ points: false, progress: false, recap: false });
  const [offlineSince, setOfflineSince] = useState<number | null>(null);
  const [asks, setAsks] = useState<LiveBrainAsks>(NO_ASKS);
  const [typeChanged, setTypeChanged] = useState(false);
  /** Point ids whose words were already on screen as a draft: they take the card's place without entering again. */
  const [fromDraft, setFromDraft] = useState<string[]>([]);

  const turnsRef = useRef(turns);
  turnsRef.current = turns;
  const callRef = useRef(call);
  callRef.current = call;
  const activeRef = useRef(active);
  activeRef.current = active;
  const sayViewRef = useRef(sayView);
  sayViewRef.current = sayView;
  const cardRef = useRef(cardMode);
  cardRef.current = cardMode;

  const commit = useCallback((next: typeof stateRef.current) => {
    stateRef.current = next;
    setViewState(next);
  }, []);
  const mutate = useCallback((fn: (state: typeof stateRef.current) => typeof stateRef.current) => commit(fn(stateRef.current)), [commit]);

  // ---- connection: two failed readings in a row and the views say so; a good one clears it ----
  const failuresRef = useRef(0);
  const lastOkRef = useRef(Date.now());
  const succeeded = () => {
    failuresRef.current = 0;
    lastOkRef.current = Date.now();
    setOfflineSince(null);
  };
  const failed = () => {
    failuresRef.current += 1;
    if (failuresRef.current >= OFFLINE_AFTER) setOfflineSince(lastOkRef.current);
  };
  /** A reading the backend refused (4xx: a reason or endpoint it does not have yet) is not a lost connection. */
  const refused = (error: unknown) => {
    const status = (error as { status?: unknown })?.status;
    return typeof status === "number" && status >= 400 && status < 500;
  };

  // ---- what the rep did, logged (contract §2.4): batched, fire-and-forget ----
  const eventsRef = useRef<{ callId: string | null; queue: LiveUiEvent[]; timer: number | undefined; off: boolean }>({
    callId: null,
    queue: [],
    timer: undefined,
    off: false,
  });
  const flushEvents = useCallback(() => {
    const box = eventsRef.current;
    window.clearTimeout(box.timer);
    box.timer = undefined;
    const { callId: id, queue } = box;
    box.queue = [];
    if (!id || box.off) return;
    for (let at = 0; at < queue.length; at += EVENTS_PER_REQUEST) {
      void postEvents(id, queue.slice(at, at + EVENTS_PER_REQUEST)).then((status) => {
        // A backend without the endpoint: nothing more is sent for this call.
        if ((status === 404 || status === 405) && eventsRef.current.callId === id) eventsRef.current.off = true;
      });
    }
  }, []);
  const logEvent = useCallback(
    (kind: string, fields: Omit<LiveUiEvent, "kind" | "at"> = {}) => {
      const box = eventsRef.current;
      if (!activeRef.current || !box.callId || box.off || !EVENT_KINDS.has(kind)) return;
      box.queue.push({ kind, at: new Date().toISOString(), ...fields });
      if (box.queue.length >= EVENTS_PER_REQUEST) flushEvents();
      else if (box.timer === undefined) box.timer = window.setTimeout(flushEvents, EVENTS_MS);
    },
    [flushEvents],
  );

  // ---- the readings ----
  const askedRef = useRef<{ points: LiveReason | null; progress: LiveReason | null }>({ points: null, progress: null });
  const controllersRef = useRef<{ points: AbortController | null; progress: AbortController | null; recap: AbortController | null; card: AbortController | null }>({
    points: null,
    progress: null,
    recap: null,
    card: null,
  });
  /** The previous card reading's `read_t` (seconds into the call): a long stretch is read once per stretch. */
  const lastCardReadRef = useRef<number | null>(null);
  const typeChangedRef = useRef(false);
  const seqRef = useRef({ responder: 0, recap: 0, step: 0, rewrite: 0 });
  /** Responder about one tapped bubble: the turn it reads (kept with the ask, like its reason). */
  const askedTurnRef = useRef<string | null>(null);
  const oneShotRef = useRef<{ step: AbortController | null; rewrite: AbortController | null }>({ step: null, rewrite: null });

  const readingCall = (): ReadingCall => ({
    callId: callRef.current.callId ?? "",
    callMode: callRef.current.callMode ?? "meeting",
    contactId: callRef.current.contactId,
    typeKey: callRef.current.typeKey,
    prepActive: callRef.current.prepActive,
    typeLabel: callRef.current.typeLabel,
    demoBuyerId: callRef.current.demoBuyerId,
  });

  const runPoints = async (spec: Spec, options: { asked: boolean }) => {
    const reason = options.asked && askedRef.current.points ? askedRef.current.points : spec.reason;
    askedRef.current.points = null;
    const focusTurn = reason === "responder" ? askedTurnRef.current : null;
    askedTurnRef.current = null;
    const all = toWireTurns(turnsRef.current);
    // Responder about a tapped bubble reads that sentence: the call up to it, from it.
    const wire = focusTurn ? turnsUpTo(all, focusTurn) ?? all : all;
    const responder = reason === "responder";
    if (!activeRef.current || !wire.length) {
      if (responder) setAsks((a) => ({ ...a, responder: { seq: seqRef.current.responder, status: "nothing", point_id: null, next: null } }));
      return;
    }
    const controller = new AbortController();
    controllersRef.current.points = controller;
    const body = buildReading({
      call: readingCall(),
      turns: wire,
      state: stateRef.current,
      reason,
      mark: spec.mark,
      producer: "points",
      sayView: sayViewRef.current,
      focusTurn: focusTurn && wire !== all ? focusTurn : null,
    });
    setReading((r) => ({ ...r, points: true }));
    let text = "";
    let result: (Record<string, unknown> & { points?: ResultPoint[] }) | null = null;
    let lastDrafts: LiveDraft[] = [];
    try {
      await streamPoints(
        body,
        (event) => {
          if (event.type === "token") {
            text += event.text;
            lastDrafts = streamedPoints(text);
            setDrafts(lastDrafts);
          } else if (event.type === "result") {
            result = event;
          } else if (event.type === "error") {
            throw new LiveBrainError(502, event.message ?? "the live brain could not answer");
          }
        },
        controller.signal,
      );
      if (!result) throw new LiveBrainError(502, "no result");
      succeeded();
      const before = stateRef.current;
      const merged = applyPoints(before, result, { asked: responder });
      commit(merged);
      for (const point of merged.points) {
        const was = before.points.find((p: ResultPoint) => p.id === point.id);
        if (was && was.outcome !== "open" && point.outcome === "open") logEvent("reopened", { point_id: point.id });
      }
      const said = new Set(lastDrafts.map((d) => d.say).filter(Boolean));
      const landed = (result.points ?? []).map((p: { id: string }) => p.id).filter((id: string) => merged.points.some((p: { id: string }) => p.id === id));
      setFromDraft((ids) => [
        ...ids,
        ...landed.filter((id: string) => said.has(pointSays(merged.points.find((p: { id: string }) => p.id === id) ?? { answer: null, fallback: null }))),
      ]);
      if (responder) {
        const found = landed.length ? landed[landed.length - 1] : null;
        // Nothing to answer: the missing item that matters most, with its question (null until the backend gives one).
        const next = found ? null : nextAsk((result as Record<string, unknown>).next);
        setAsks((a) => ({ ...a, responder: { seq: seqRef.current.responder, status: found ? "found" : "nothing", point_id: found, next } }));
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      failed();
      if (responder) setAsks((a) => ({ ...a, responder: null }));
      if (!(error instanceof LiveBrainError)) console.warn("live brain: points reading failed", error);
    } finally {
      if (controllersRef.current.points === controller) controllersRef.current.points = null;
      setDrafts([]);
      // The reading wrote its card (or found nothing to answer): what was spotted has done its job.
      setSpotted(null);
      setReading((r) => ({ ...r, points: false }));
    }
  };

  const runProgress = async (spec: Spec, options: { asked: boolean }) => {
    const reason = options.asked && askedRef.current.progress ? askedRef.current.progress : spec.reason;
    askedRef.current.progress = null;
    const wire = toWireTurns(turnsRef.current);
    if (!activeRef.current || !wire.length) return;
    const controller = new AbortController();
    controllersRef.current.progress = controller;
    const changed = Boolean(spec.typeChanged) || typeChangedRef.current;
    const body = buildReading({
      call: readingCall(),
      turns: wire,
      state: stateRef.current,
      reason,
      mark: spec.mark,
      producer: "progress",
      typeChanged: changed,
      sayView: sayViewRef.current,
    });
    setReading((r) => ({ ...r, progress: true }));
    try {
      const result = await readSlow<Record<string, unknown>>("progress", body, controller.signal);
      succeeded();
      mutate((s) => applyProgress(s, result));
      if (changed) {
        typeChangedRef.current = false;
        setTypeChanged(false);
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      failed();
      if (!(error instanceof LiveBrainError) && !(error as { status?: number })?.status) console.warn("live brain: progress reading failed", error);
    } finally {
      if (controllersRef.current.progress === controller) controllersRef.current.progress = null;
      setReading((r) => ({ ...r, progress: false }));
    }
  };

  /** Responder in card mode: what it asked for, kept with the ask (a newer automatic checkpoint may replace its words). */
  const askedCardRef = useRef<{ turnId: string | null } | null>(null);

  /**
   * A strategic card reading: ONE card (the one still open fades) or nothing, merged like a points result. Responder asks
   * the same brain at once ("what do I say now?"): its answer takes the screen, and says whether it found one.
   */
  /** The card reading in flight, and whether the rep asked for it. */
  const cardRunRef = useRef<{ controller: AbortController; kind: "automatic" | "asked" } | null>(null);
  /** A new reading of their words takes the place of the automatic one still in flight (supersedesReading). */
  const supersedeCard = (reason: LiveReason) => {
    const running = cardRunRef.current;
    if (!running || !supersedesReading({ reason, inFlight: running.kind })) return;
    running.controller.abort();
    logEvent("superseded", { detail: { reason } });
  };

  const runCard = async (queued: Spec, options: { asked: boolean } = { asked: false }) => {
    const asked = options.asked && askedCardRef.current ? askedCardRef.current : null;
    askedCardRef.current = null;
    // The rep asked: never an early reading (its answer is theirs to see at once).
    const spec: Spec = asked ? { ...queued, reason: "responder", turnId: asked.turnId, early: undefined } : queued;
    const all = toWireTurns(turnsRef.current);
    const wire = spec.turnId ? turnsUpTo(all, spec.turnId) ?? all : all;
    const responder = spec.reason === "responder";
    if (!activeRef.current || !wire.length) {
      if (responder) setAsks((a) => ({ ...a, responder: { seq: seqRef.current.responder, status: "nothing", point_id: null, next: null } }));
      return;
    }
    const controller = new AbortController();
    controllersRef.current.card = controller;
    cardRunRef.current = { controller, kind: responder ? "asked" : "automatic" };
    const body = buildCardReading({
      call: readingCall(),
      turns: wire,
      state: stateRef.current,
      reason: spec.reason,
      mark: spec.mark,
      sayView: sayViewRef.current,
      objection: spec.objection ?? null,
      lastReadT: lastCardReadRef.current,
      nowT: callRef.current.elapsed ? clockSeconds(callRef.current.elapsed.get()) : null,
      early: Boolean(spec.early),
    });
    if (spec.early) earlyRef.current = { key: spec.early.key, controller };
    setReading((r) => ({ ...r, points: true }));
    try {
      const result = await readCard(body, controller.signal);
      succeeded();
      if (spec.early) {
        // Read before it was known they had stopped: shown only when they said nothing more and stayed quiet.
        const outcome = earlyOutcome({ sameWords: keyRef.current === spec.early.key, spoke: spokeRef.current });
        logEvent(outcome === "show" ? "early_kept" : "early_dropped", { detail: { result: String(result.event ?? ""), outcome } });
        if (outcome !== "show") {
          // Their voice came back without new words yet: their next pause, or their next words, brings the next check.
          if (outcome === "recheck") spec.early.again();
          return;
        }
        markRef.current = { turnKey: spec.early.turnKey, length: spec.early.length };
        lastPointsAtRef.current = Date.now();
        repReadRef.current = { words: repWords(turnsRef.current), at: Date.now() };
        readers.current!.progress.request({ reason: "turn_end", mark: spec.mark });
      }
      if (typeof result.read_t === "number" && !String(result.event ?? "").startsWith("skipped")) lastCardReadRef.current = result.read_t;
      if (result.points?.length || result.closed?.length) commit(applyPoints(stateRef.current, result, { asked: responder }));
      if (responder) {
        const found = result.points?.[0]?.id ?? null;
        setAsks((a) => ({ ...a, responder: { seq: seqRef.current.responder, status: found ? "found" : "nothing", point_id: found, next: null } }));
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (responder) setAsks((a) => ({ ...a, responder: null }));
      if (!refused(error)) failed();
    } finally {
      if (controllersRef.current.card === controller) controllersRef.current.card = null;
      if (cardRunRef.current?.controller === controller) cardRunRef.current = null;
      if (earlyRef.current?.controller === controller) earlyRef.current = null;
      setReading((r) => ({ ...r, points: false }));
    }
  };

  /**
   * A reading that only answers the rep (a rewrite, a step question): the latest of each kind wins, it adds no points and
   * moves no cursor. A backend that does not know the reason yet answers 4xx: then there is just nothing new.
   */
  const readOnce = async (which: "rewrite" | "step", reason: LiveReason, target: ReadingTarget): Promise<Record<string, unknown> | null> => {
    oneShotRef.current[which]?.abort();
    const wire = toWireTurns(turnsRef.current);
    // A step's question needs no words yet: it opens from the step and what is known about the client.
    if (!activeRef.current || (!wire.length && which !== "step")) return null;
    const controller = new AbortController();
    oneShotRef.current[which] = controller;
    try {
      const body = buildReading({ call: readingCall(), turns: wire, state: stateRef.current, reason, producer: "points", target, sayView: sayViewRef.current });
      const result = await pointsResult(body, controller.signal);
      succeeded();
      return result;
    } catch (error) {
      if (controller.signal.aborted) throw error;
      if (!refused(error)) failed();
      return null;
    } finally {
      if (oneShotRef.current[which] === controller) oneShotRef.current[which] = null;
    }
  };

  // The readers see the latest closures: a reading is built when it starts, not when it was asked for.
  const runPointsRef = useRef(runPoints);
  runPointsRef.current = runPoints;
  const runProgressRef = useRef(runProgress);
  runProgressRef.current = runProgress;
  const runCardRef = useRef(runCard);
  runCardRef.current = runCard;
  const readers = useRef<{ points: ReturnType<typeof createReader>; progress: ReturnType<typeof createReader>; card: ReturnType<typeof createReader> } | null>(null);
  if (!readers.current) {
    readers.current = {
      points: createReader((spec: Spec, o: { asked: boolean }) => runPointsRef.current(spec, o)),
      progress: createReader((spec: Spec, o: { asked: boolean }) => runProgressRef.current(spec, o)),
      card: createReader((spec: Spec, o: { asked: boolean }) => runCardRef.current(spec, o)),
    };
  }

  // ---- checkpoints ----
  const backstopRef = useRef<number | undefined>(undefined);
  /** Their words as last seen (the key of their latest turn), their audio's pause, and whether they spoke during an early reading. */
  const keyRef = useRef("");
  const pausedRef = useRef<boolean | null>(null);
  const spokeRef = useRef(false);
  const earlyRef = useRef<{ key: string; controller: AbortController } | null>(null);
  /** Their words the turn check called unfinished while their audio said they were still speaking: checked again at their next pause. */
  const waitingRef = useRef<AssistTurn | null>(null);
  const markRef = useRef<ReadMark>(null);
  const lastPointsAtRef = useRef<number | null>(null);
  const repReadRef = useRef({ words: 0, at: null as number | null });

  /** A checkpoint reading: points (or the strategic card) and progress (a long turn reads only points). */
  const read = (reason: LiveReason, mark: ReadMark, only?: "points", objection?: string | null) => {
    lastPointsAtRef.current = Date.now();
    repReadRef.current = { words: repWords(turnsRef.current), at: Date.now() };
    if (cardRef.current) {
      supersedeCard(reason);
      readers.current!.card.request({ reason, mark, objection: objection ?? null });
    } else readers.current!.points.request({ reason, mark });
    if (!only) readers.current!.progress.request({ reason, mark });
  };

  const { paused, quietSinceRef: _quiet } = useProspectPause(active ? call.levels : null);
  void _quiet;
  const lastKeyRef = useRef("");
  const checkRef = useRef<AbortController | null>(null);

  const found = active ? assistTurn(turns, markRef.current) : null;
  const key = found?.key ?? "";
  keyRef.current = key;
  pausedRef.current = paused;
  if (paused === false) spokeRef.current = true;
  // They went on: a reading asked for early is about words that are no longer their last. Stop it; the new words are checked.
  if (earlyRef.current && earlyRef.current.key !== key) earlyRef.current.controller.abort();
  if (waitingRef.current && waitingRef.current.key !== key) waitingRef.current = null;

  /** `forced`: the audio never paused and no new words came for SPEAKING_NET_MS; the words are read whatever the verdict. */
  const check = (ctx: NonNullable<typeof found>, final: boolean, forced = false) => {
    lastKeyRef.current = ctx.key;
    window.clearTimeout(backstopRef.current);
    waitingRef.current = null;
    checkRef.current?.abort();
    const controller = new AbortController();
    checkRef.current = controller;
    // The conversation around their words is read now, for this check, from the turns their words were seen in.
    void readTurn(
      { ...withWindow(ctx), ...(callRef.current.callId && { callId: callRef.current.callId }), ...(callRef.current.typeKey && { typeKey: callRef.current.typeKey }) },
      controller.signal,
    ).then((turn) => {
      if (controller.signal.aborted) return;
      const previous = markRef.current;
      // A question or an objection: the rep sees its card now, the answer follows (a turn not finished says "Preparando").
      // The strategic card may stay silent: nothing shows before it decides.
      if (!cardRef.current) setSpotted(spottedDraft(turn, ctx.latestTurn));
      const plan = turn && turn.finished === false && !forced
        ? unfinishedPlan({ card: cardRef.current, paused: pausedRef.current, final })
        : "read";
      if (plan === "wait") {
        // "Still going" and their audio says so too: nothing is read in the middle of their sentence.
        logEvent("held_speaking", { detail: { final } });
        waitForPause(ctx);
        return;
      }
      if (plan !== "read") {
        // A breath, not an end: a long turn is read every LONG_TURN_MS.
        if (longTurnDue({ lastReadAt: lastPointsAtRef.current, now: Date.now() })) {
          markRef.current = { turnKey: ctx.turnKey, length: ctx.length };
          read("long_turn", previous, "points");
        } else if (plan === "early") {
          // The check says "still going" and they are quiet: in 7 of 10 such checks in production nothing more came
          // within 2.5 s. The brain reads now instead of after the wait; its card shows only if they stay quiet.
          spokeRef.current = false;
          supersedeCard("turn_end");
          readers.current!.card.request({
            reason: "turn_end", mark: previous, objection: turnObjection(turn),
            early: { key: ctx.key, turnKey: ctx.turnKey, length: ctx.length, again: () => waitForPause(ctx) },
          });
        } else {
          // No audio to go by: wait and ask again, final.
          backstopRef.current = window.setTimeout(() => check(ctx, true), BACKSTOP_MS);
        }
        return;
      }
      markRef.current = { turnKey: ctx.turnKey, length: ctx.length };
      read("turn_end", previous, undefined, turnObjection(turn));
    });
  };

  /** Unfinished words wait for their pause (checked again then) or for more words; an audio that never pauses is not waited for forever. */
  const waitForPause = (ctx: NonNullable<typeof found>) => {
    window.clearTimeout(backstopRef.current);
    if (pausedRef.current === true) {
      // Already quiet again (their voice came back during an early reading and stopped): the words they added may
      // still be arriving. If none do, the same words are checked again.
      backstopRef.current = window.setTimeout(() => check(ctx, false), BACKSTOP_MS);
      return;
    }
    waitingRef.current = ctx;
    backstopRef.current = window.setTimeout(() => {
      logEvent("held_net");
      check(ctx, true, true);
    }, SPEAKING_NET_MS);
  };

  useEffect(() => {
    const waiting = waitingRef.current;
    if (paused !== true || !waiting || waiting.key !== keyRef.current) return;
    check(waiting, false);
    // Only their pause starts this: the words that wait are in the ref.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paused]);

  useEffect(() => {
    if (!found || key === lastKeyRef.current) return;
    const plan = turnCheck({ settled: found.settled, paused });
    const timer = window.setTimeout(() => check(found, plan.final), plan.afterMs);
    return () => window.clearTimeout(timer);
    // The key captures every change in their words; found is derived from it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, paused]);
  useEffect(() => () => window.clearTimeout(backstopRef.current), [key]);

  // After the rep's turns: their lines may settle a point or tick a step. Nothing new shows then.
  const repTotal = useMemo(() => repWords(turns), [turns]);
  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => {
      const { words, at } = repReadRef.current;
      if (!repReadingDue({ words: repTotal, readWords: words, lastReadAt: at, now: Date.now() })) return;
      const open = stateRef.current.points.some((p: { outcome: string }) => p.outcome === "open" || p.outcome === "unanswered");
      repReadRef.current = { words: repTotal, at: Date.now() };
      readers.current!.progress.request({ reason: "rep_turn", mark: markRef.current });
      // The card producer decides in code whether the rep has held the floor long enough to read.
      if (cardRef.current) readers.current!.card.request({ reason: "rep_turn", mark: markRef.current });
      else if (open) readers.current!.points.request({ reason: "rep_turn", mark: markRef.current });
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [repTotal, active]);

  // ---- the call's type ----
  const typeKey = call.typeKey ?? null;
  const typeRef = useRef<string | null>(typeKey);
  useEffect(() => {
    const before = typeRef.current;
    typeRef.current = typeKey;
    if (before === typeKey || !typeKey) return;
    if (before) {
      // Another playbook: it comes in as a whole and the whole call is read again under it.
      mutate(resetForType);
      typeChangedRef.current = true;
      setTypeChanged(true);
    } else {
      mutate(clearProgressCursor);
    }
    if (activeRef.current && turnsRef.current.length) readers.current!.progress.request({ reason: "turn_end", mark: null, typeChanged: Boolean(before) });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typeKey]);

  // ---- a new call, or help switched off ----
  useEffect(() => {
    controllersRef.current.points?.abort();
    controllersRef.current.progress?.abort();
    controllersRef.current.recap?.abort();
    controllersRef.current.card?.abort();
    oneShotRef.current.step?.abort();
    oneShotRef.current.rewrite?.abort();
    askedTurnRef.current = null;
    window.clearTimeout(backstopRef.current);
    waitingRef.current = null;
    // The last call's events go out under its own id; this call starts its own.
    flushEvents();
    eventsRef.current = { callId, queue: [], timer: undefined, off: false };
    commit(emptyLiveState(callId ?? ""));
    markRef.current = null;
    lastKeyRef.current = "";
    lastPointsAtRef.current = null;
    lastCardReadRef.current = null;
    repReadRef.current = { words: 0, at: null };
    typeChangedRef.current = false;
    failuresRef.current = 0;
    lastOkRef.current = Date.now();
    seqRef.current = { responder: 0, recap: 0, step: 0, rewrite: 0 };
    setDrafts([]);
    setSpotted(null);
    setFromDraft([]);
    setAsks(NO_ASKS);
    setTypeChanged(false);
    setOfflineSince(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [callId]);

  useEffect(() => {
    if (active) return;
    checkRef.current?.abort();
    controllersRef.current.points?.abort();
    controllersRef.current.progress?.abort();
    controllersRef.current.card?.abort();
    oneShotRef.current.step?.abort();
    oneShotRef.current.rewrite?.abort();
    window.clearTimeout(backstopRef.current);
    waitingRef.current = null;
    flushEvents();
    setDrafts([]);
    setReading({ points: false, progress: false, recap: false });
  }, [active, flushEvents]);

  useEffect(
    () => () => {
      checkRef.current?.abort();
      controllersRef.current.points?.abort();
      controllersRef.current.progress?.abort();
      controllersRef.current.recap?.abort();
      controllersRef.current.card?.abort();
      oneShotRef.current.step?.abort();
      oneShotRef.current.rewrite?.abort();
      window.clearTimeout(backstopRef.current);
      flushEvents();
    },
    [flushEvents],
  );

  // ---- the rep's asks and marks ----
  /** Responder: reads the last minute; with `turnId`, only that bubble (the rep tapped it). */
  const responder = useCallback(
    (turnId?: string) => {
      if (!activeRef.current) return;
      seqRef.current.responder += 1;
      setAsks((a) => ({ ...a, responder: { seq: seqRef.current.responder, status: "reading", point_id: null, next: null } }));
      askedRef.current.points = "responder";
      askedTurnRef.current = turnId ?? null;
      logEvent(turnId ? "bubble" : "responder", turnId ? { detail: { turn_id: turnId } } : {});
      // Card mode: the strategic brain answers "what do I say now?" from the conversation (a different move each time).
      if (cardRef.current) {
        askedCardRef.current = { turnId: turnId ?? null };
        return readers.current!.card.request({ reason: "responder", mark: null, turnId: turnId ?? null }, { asked: true });
      }
      readers.current!.points.request({ reason: "responder", mark: null }, { asked: true });
    },
    [logEvent],
  );

  /** Another version of a point on screen; `version`: how many versions the island already has. */
  const rewrite = useCallback(
    async (pointId: string, version: number) => {
      if (!activeRef.current) return;
      const point = stateRef.current.points.find((p: ResultPoint) => p.id === pointId);
      seqRef.current.rewrite += 1;
      const seq = seqRef.current.rewrite;
      logEvent("rewrite", { point_id: pointId, detail: { version } });
      if (!point || !point.versions?.length) return setAsks((a) => ({ ...a, rewrite: { seq, point_id: pointId, status: "none" } }));
      setAsks((a) => ({ ...a, rewrite: { seq, point_id: pointId, status: "reading" } }));
      let result: Record<string, unknown> | null = null;
      try {
        result = await readOnce("rewrite", "rewrite", { point_id: pointId, version });
      } catch {
        return; // a newer rewrite took its place
      }
      const answer = result?.rewrite as { point_id?: string; version?: number; answer?: string | null } | null | undefined;
      const before = stateRef.current;
      const after = answer?.point_id === pointId ? applyRewrite(before, { point_id: pointId, version: answer.version ?? version, answer: answer.answer ?? null }) : before;
      if (after !== before) commit(after);
      setAsks((a) => (a.rewrite?.seq === seq ? { ...a, rewrite: { seq, point_id: pointId, status: after !== before ? "ready" : "none" } } : a));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [commit, logEvent],
  );

  /** A question for one pending step or data item (the Pasos tap), written from the call. */
  const askStep = useCallback(
    async (kind: "step" | "data", id: string) => {
      if (!activeRef.current) return;
      seqRef.current.step += 1;
      const seq = seqRef.current.step;
      logEvent("ask_step", { step_kind: kind, step_id: id });
      setAsks((a) => ({ ...a, step: { seq, kind, id, status: "reading", question: null } }));
      let result: Record<string, unknown> | null = null;
      try {
        result = await readOnce("step", "ask_step", { kind, id });
      } catch {
        return;
      }
      const asked = result?.step_question as { kind?: string; id?: string; question?: string | null } | null | undefined;
      const question = asked?.id === id && typeof asked.question === "string" && asked.question.trim() ? asked.question.trim() : null;
      setAsks((a) => (a.step?.seq === seq ? { ...a, step: { seq, kind, id, status: "ready", question } } : a));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [logEvent],
  );

  const preguntar = useCallback(() => {
    if (!activeRef.current) return;
    askedRef.current.progress = "preguntar";
    readers.current!.progress.request({ reason: "preguntar", mark: null }, { asked: true });
  }, []);

  const resumen = useCallback(async () => {
    if (!activeRef.current) return;
    controllersRef.current.recap?.abort();
    const controller = new AbortController();
    controllersRef.current.recap = controller;
    seqRef.current.recap += 1;
    const seq = seqRef.current.recap;
    const wire = toWireTurns(turnsRef.current);
    const upTo = wire.length ? wire[wire.length - 1] : null;
    setAsks((a) => ({ ...a, recap: { seq, status: "reading", up_to_t: upTo?.t ?? null, lines: [], unknown: [] } }));
    setReading((r) => ({ ...r, recap: true }));
    try {
      const body = buildReading({ call: readingCall(), turns: wire, state: stateRef.current, reason: "resumen", producer: "recap", sayView: sayViewRef.current });
      const result = await readSlow<{ lines?: string[]; unknown?: string[] }>("recap", body, controller.signal);
      succeeded();
      setAsks((a) => ({ ...a, recap: { seq, status: "ready", up_to_t: upTo?.t ?? null, lines: result.lines ?? [], unknown: result.unknown ?? [] } }));
    } catch {
      if (controller.signal.aborted) return;
      failed();
      setAsks((a) => ({ ...a, recap: null }));
    } finally {
      if (controllersRef.current.recap === controller) controllersRef.current.recap = null;
      setReading((r) => ({ ...r, recap: false }));
    }
  }, []);

  const tickItem = useCallback(
    (id: string, kind: Kind) => {
      mutate((s) => tick(s, id, kind));
      logEvent("tick", { step_kind: kind, step_id: id });
      // Ahora and Falta follow the rep's mark on the next reading.
      askedRef.current.progress = "preguntar";
      readers.current!.progress.request({ reason: "preguntar", mark: null }, { asked: true });
    },
    [mutate, logEvent],
  );
  const untickItem = useCallback(
    (id: string, kind: Kind) => {
      mutate((s) => untick(s, id, kind));
      logEvent("untick", { step_kind: kind, step_id: id });
    },
    [mutate, logEvent],
  );
  const dismiss = useCallback(
    (id: string) => {
      mutate((s) => dismissPoint(s, id));
      logEvent("dismissed", { point_id: id });
    },
    [mutate, logEvent],
  );

  /** An event the island logs on its own (what it showed, what the rep opened): its `id` goes where the kind says. */
  const islandEvent = useCallback(
    (action: { [key: string]: unknown }) => {
      const kind = typeof action.kind === "string" ? action.kind : "";
      const text = (value: unknown) => (typeof value === "string" && value ? value : undefined);
      const id = text(action.id);
      const fields: Omit<LiveUiEvent, "kind" | "at"> = {};
      const pointId = text(action.point_id) ?? (POINT_EVENTS.has(kind) ? id : undefined);
      const stepId = text(action.step_id) ?? (STEP_EVENTS.has(kind) ? id : undefined);
      if (pointId) fields.point_id = pointId;
      if (stepId) fields.step_id = stepId;
      if (action.step_kind === "step" || action.step_kind === "data" || action.step_kind === "goal") fields.step_kind = action.step_kind;
      const detail = action.detail && typeof action.detail === "object" ? { ...(action.detail as Record<string, unknown>) } : {};
      if (id && id !== pointId && id !== stepId) detail.id = id;
      if (Object.keys(detail).length) fields.detail = detail;
      logEvent(kind, fields);
    },
    [logEvent],
  );

  /** Closes the Responder ask once its point is dealt with by the view (the island reads `asks`). */
  const clearAsk = useCallback((which: "responder" | "recap") => setAsks((a) => ({ ...a, [which]: null })), []);

  // ---- what the island asks for ----
  const handlersRef = useRef({ responder, preguntar, resumen, tickItem, untickItem, dismiss, rewrite, askStep, islandEvent });
  handlersRef.current = { responder, preguntar, resumen, tickItem, untickItem, dismiss, rewrite, askStep, islandEvent };
  useEffect(() => {
    if (!flag) return;
    return getDesktopBridge()?.shell.onLiveAction?.((action) => {
      const h = handlersRef.current;
      const id = typeof action.id === "string" ? action.id : "";
      const kind = action.kind === "data" || action.kind === "goal" ? action.kind : "step";
      switch (action.type) {
        case "responder": return h.responder();
        case "preguntar": return h.preguntar();
        case "resumen": return void h.resumen();
        case "tick": return id ? h.tickItem(id, kind) : undefined;
        case "untick": return id ? h.untickItem(id, kind) : undefined;
        case "dismiss": return id ? h.dismiss(id) : undefined;
        case "rewrite": {
          const version = typeof action.version === "number" && Number.isFinite(action.version) ? Math.max(0, Math.floor(action.version)) : 1;
          return id ? void h.rewrite(id, version) : undefined;
        }
        case "ask_step": return id && (action.kind === "step" || action.kind === "data") ? void h.askStep(action.kind, id) : undefined;
        case "responder_turn": return typeof action.turn_id === "string" && action.turn_id ? h.responder(action.turn_id) : undefined;
        case "event": return h.islandEvent(action);
        default: return undefined;
      }
    });
  }, [flag]);

  // ---- the preparation of this contact's call: context it adds to the type's playbook, never a script ----
  const contactId = call.contactId ?? null;
  const prepQuery = useQuery({
    queryKey: prepForContactKey(contactId ?? ""),
    queryFn: () => prepsApi.forContact(contactId as string),
    enabled: flag && Boolean(contactId),
    staleTime: 60_000,
    retry: false,
  });
  const prep = contactId ? (prepQuery.data?.prep ?? null) : null;

  // ---- the playbook's words for the ids ----
  const editor = useQuery({
    // The published version, the one the brain reads: a manager's pending draft would list steps the call does not have.
    queryKey: ["live-brain-playbook", typeKey, "live"],
    queryFn: () => playbooksApi.liveEditor(typeKey as string),
    enabled: flag && Boolean(typeKey),
    staleTime: 5 * 60_000,
    retry: false,
  });
  const playbook = useMemo(
    () =>
      typeKey
        ? playbookView({
            key: typeKey,
            name: call.typeLabel ?? state.progress.playbook?.name ?? null,
            hasPlaybook:
              state.progress.has_playbook ||
              Boolean((call.prepActive && prep?.steps.length) || editor.data?.steps?.length || editor.data?.qualification?.length),
            // The company's steps stay: a preparation is context, never a script. What is not known yet about this
            // client joins what to find out (the backend reads it the same way, call_preps.snapshot).
            // On the preparation its milestones are the steps; either way what is not known yet about this client joins
            // what to find out (the backend reads it the same way, call_preps.snapshot).
            editor: withPrepUnknowns(
              call.prepActive && prep?.steps.length ? { ...(editor.data ?? {}), steps: prep.steps } : (editor.data ?? null),
              prep?.qualification ?? [],
            ),
            aids: state.progress.aids,
            partLists: state.progress.part_lists,
          })
        : null,
    [typeKey, call.typeLabel, call.prepActive, state.progress.playbook, state.progress.has_playbook, state.progress.aids, state.progress.part_lists, editor.data, prep],
  );

  // ---- the contact: who they are before this call (only what the CRM and earlier calls say) ----
  const integrations = useIntegrations();
  const crm = integrations.data?.find((c) => c.status === "connected" && (c.provider === "hubspot" || c.provider === "pipedrive"))?.provider ?? "hubspot";
  const activity = useQuery({
    queryKey: ["live-brain-contact", crm, contactId],
    queryFn: () => api.get<Parameters<typeof contactBrief>[1]>(`/contacts/${encodeURIComponent(contactId as string)}/recent-activity?connection_id=${crm}`),
    enabled: flag && Boolean(contactId),
    staleTime: 10 * 60_000,
    retry: false,
  });
  // The current values of the type's «Campos» for them, as the brain reads them.
  const fieldValues = useQuery({
    queryKey: fieldValuesKey(typeKey ?? "", contactId ?? ""),
    queryFn: () => playbooksApi.fieldValues(typeKey as string, contactId as string),
    enabled: flag && Boolean(typeKey && contactId),
    staleTime: 5 * 60_000,
    retry: false,
  });
  const contact = useMemo(
    () => contactContext(contactBrief(call.contactName, contactId ? activity.data : null), prep, fieldValues.data?.values),
    [call.contactName, contactId, activity.data, prep, fieldValues.data],
  );

  // ---- the island: the whole state, throttled and as changes ----
  // Built and serialized when what it holds changes, not on every render: the hook renders with each transcript update
  // and each move of the call's meters, and the state it carries grows with the call.
  const payload = useMemo(
    () =>
      flag && callId
        ? liveBrainPayload({
            on: helpOn, callId, state, playbook, reading, offlineSince, drafts: drafts.length ? drafts : spotted && helpOn ? [spotted] : [], asks, typeChanged,
            view: sayView ? "say" : "tabs", contact,
          })
        : null,
    [flag, callId, helpOn, state, playbook, reading, offlineSince, drafts, spotted, asks, typeChanged, sayView, contact],
  );
  const json = useMemo(() => JSON.stringify(payload), [payload]);
  const pushed = useRef<string | undefined>(undefined);
  const pushTimer = useRef<number | undefined>(undefined);
  const latest = useRef(payload);
  latest.current = payload;
  useEffect(() => {
    if (json === pushed.current || pushTimer.current !== undefined) return;
    pushTimer.current = window.setTimeout(() => {
      pushTimer.current = undefined;
      const now = JSON.stringify(latest.current);
      if (now === pushed.current) return;
      pushed.current = now;
      getDesktopBridge()?.shell.setState({ liveBrain: latest.current });
    }, PUSH_MS);
  }, [json]);
  useEffect(
    () => () => {
      window.clearTimeout(pushTimer.current);
      pushTimer.current = undefined;
      if (pushed.current !== undefined && pushed.current !== "null") getDesktopBridge()?.shell.setState({ liveBrain: null });
    },
    [],
  );

  return {
    /** The strategic card answers the automatic readings and Responder (company flag LIVE_CARD_ENABLED). */
    cardMode,
    state,
    playbook,
    drafts,
    reading,
    offlineSince,
    asks,
    typeChanged,
    fromDraft,
    contact,
    responder,
    preguntar,
    resumen,
    rewrite,
    askStep,
    tick: tickItem,
    untick: untickItem,
    dismiss,
    clearAsk,
  };
}

export type LiveBrain = ReturnType<typeof useLiveBrain>;
