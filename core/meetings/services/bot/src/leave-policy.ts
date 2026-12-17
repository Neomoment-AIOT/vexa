/**
 * Robust meeting-bot lobby & leave-decision policy (NOTETAKER-ROBUST-01).
 *
 * Acceptance rules enforced here:
 *   3a. Lobby display name defaults to "Claude AI SC (Suhail's note taker)".
 *   3.  Lobby wait: when a scheduled meeting end is known, wait until scheduled end
 *       (never capped at 900 s / 15 min).
 *   4.  Never false-leave: participant count alone NEVER ends the bot.
 *       Leave only when:
 *         (a) Teams/Meet explicitly signals call ended or bot removed, OR
 *         (b) now >= scheduledEnd AND continuously alone for 5 minutes AND
 *             roster has been independently re-checked 3 consecutive times.
 */
import type { AlonenessAdapter, AlonenessVerdict, RemoteAudioActivitySnapshot } from './aloneness.js';

export const DEFAULT_LOBBY_DISPLAY_NAME = "Claude AI SC (Suhail's note taker)";
export const POST_SCHEDULED_END_ALONE_MS = 5 * 60 * 1000;
export const REQUIRED_ROSTER_EMPTY_CHECKS = 3;
export const MIN_LOBBY_WAIT_MS = 60_000;

/** Parse an ISO timestamp or epoch-ms value into epoch ms, or undefined if invalid. */
export function parseTimestampMs(raw: unknown): number | undefined {
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) return raw;
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!trimmed) return undefined;
    if (/^\d+$/.test(trimmed)) {
      const n = Number(trimmed);
      return Number.isFinite(n) && n > 0 ? n : undefined;
    }
    const parsed = Date.parse(trimmed);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
  }
  return undefined;
}

/** Resolve the meeting's scheduled end time (epoch ms) from invocation or env. */
export function resolveScheduledEndMs(
  inv: { scheduledEnd?: string | number; scheduledEndAt?: string | number } | undefined,
  env: NodeJS.ProcessEnv = process.env,
): number | undefined {
  return (
    parseTimestampMs(inv?.scheduledEnd) ??
    parseTimestampMs(inv?.scheduledEndAt) ??
    parseTimestampMs(env.BOT_SCHEDULED_END) ??
    parseTimestampMs(env.MEETING_SCHEDULED_END)
  );
}

/**
 * Resolve the display name shown in the meeting lobby (Acceptance 3a).
 * - Explicit `BOT_LOBBY_DISPLAY_NAME` env var always wins.
 * - Default/generic names ("", "Vexa Join Layer", "Claude AI SC") are upgraded to
 *   "Claude AI SC (Suhail's note taker)".
 * - Any other explicit caller-provided botName is preserved.
 */
export function resolveLobbyDisplayName(
  botName: string | undefined,
  env: NodeJS.ProcessEnv = process.env,
): string {
  const envName = env.BOT_LOBBY_DISPLAY_NAME?.trim();
  if (envName) return envName;
  const trimmed = botName?.trim() ?? '';
  if (!trimmed || trimmed === 'Vexa Join Layer' || trimmed === 'Claude AI SC') {
    return DEFAULT_LOBBY_DISPLAY_NAME;
  }
  return trimmed;
}

/**
 * Resolve the lobby wait budget in milliseconds (Acceptance 3).
 * When `scheduledEndMs` is known, wait until `scheduledEndMs` (not capped at 900 s).
 */
export function resolveLobbyTimeoutMs(options: {
  scheduledEndMs?: number;
  explicitWaitingRoomTimeoutMs?: number;
  nowMs?: number;
}): number | undefined {
  const { scheduledEndMs, explicitWaitingRoomTimeoutMs } = options;
  const nowMs = options.nowMs ?? Date.now();
  if (scheduledEndMs !== undefined && Number.isFinite(scheduledEndMs)) {
    const remaining = scheduledEndMs - nowMs;
    return Math.max(MIN_LOBBY_WAIT_MS, remaining);
  }
  return explicitWaitingRoomTimeoutMs;
}

export interface LeaveDecisionInput {
  nowMs: number;
  /** Platform explicitly reported the call ended. */
  callEnded?: boolean;
  /** Platform explicitly reported the bot was removed/evicted. */
  botRemoved?: boolean;
  /** Scheduled meeting end time (epoch ms), if known. */
  scheduledEndMs?: number;
  /** Latest participant count from DOM/roster detector (NEVER sufficient alone). */
  participantCount?: number;
  /** Timestamp when the bot first appeared continuously alone, or null if not alone. */
  aloneSinceMs: number | null;
  /** Number of consecutive independent roster checks confirming the bot is alone. */
  consecutiveEmptyRosterChecks: number;
  /** Required continuous alone duration after scheduled end (default: 5 min). */
  postEndAloneMs?: number;
  /** Required consecutive empty roster checks (default: 3). */
  requiredRosterChecks?: number;
}

export interface LeaveDecision {
  shouldLeave: boolean;
  reason:
    | 'call_ended'
    | 'removed'
    | 'post_end_alone_verified'
    | 'before_scheduled_end'
    | 'not_alone'
    | 'post_end_grace_active'
    | 'roster_checks_incomplete';
}

/**
 * Pure leave-decision evaluator (Acceptance 4).
 *
 * Guarantees:
 * - Explicit `callEnded` or `botRemoved` ALWAYS leaves immediately.
 * - `participantCount` (even 0 or 1) NEVER causes a leave on its own.
 * - Before `scheduledEndMs`, the bot NEVER leaves for aloneness.
 * - After `scheduledEndMs`, the bot leaves ONLY after `postEndAloneMs` (5 min)
 *   continuous aloneness AND `requiredRosterChecks` (3) consecutive empty roster checks.
 */
export function evaluateLeaveDecision(input: LeaveDecisionInput): LeaveDecision {
  if (input.callEnded) return { shouldLeave: true, reason: 'call_ended' };
  if (input.botRemoved) return { shouldLeave: true, reason: 'removed' };

  const postEndAloneMs = input.postEndAloneMs ?? POST_SCHEDULED_END_ALONE_MS;
  const requiredRosterChecks = input.requiredRosterChecks ?? REQUIRED_ROSTER_EMPTY_CHECKS;

  if (input.scheduledEndMs !== undefined && input.nowMs < input.scheduledEndMs) {
    return { shouldLeave: false, reason: 'before_scheduled_end' };
  }

  if (input.aloneSinceMs === null) {
    return { shouldLeave: false, reason: 'not_alone' };
  }

  // Count continuous aloneness only from max(aloneSinceMs, scheduledEndMs) so silence
  // prior to scheduled end cannot trigger an immediate leave at scheduledEnd + 1ms.
  const effectiveAloneStart =
    input.scheduledEndMs !== undefined
      ? Math.max(input.aloneSinceMs, input.scheduledEndMs)
      : input.aloneSinceMs;

  if (input.nowMs - effectiveAloneStart < postEndAloneMs) {
    return { shouldLeave: false, reason: 'post_end_grace_active' };
  }

  if (input.consecutiveEmptyRosterChecks < requiredRosterChecks) {
    return { shouldLeave: false, reason: 'roster_checks_incomplete' };
  }

  return { shouldLeave: true, reason: 'post_end_alone_verified' };
}

/**
 * AlonenessAdapter that enforces Acceptance 4 inside `createSilenceAlonenessSource`.
 *
 * When `scheduledEndMs` is configured:
 * - Vetoes `left_alone` (`'not-alone'`) for the entire scheduled meeting window.
 * - After `scheduledEndMs`, requires 5 continuous minutes of aloneness AND 3 consecutive
 *   empty roster checks before allowing `'alone'`.
 * - When `scheduledEndMs` is not configured, abstains (`'alone'`) so legacy ad-hoc
 *   silence behavior is preserved.
 */
export function createScheduledEndLeaveGuardAdapter(options: {
  scheduledEndMs?: number;
  postEndAloneMs?: number;
  requiredRosterChecks?: number;
  /** Optional roster check returning number of OTHER participants (>0 means not alone). */
  checkOtherParticipants?: () => number | undefined;
}): AlonenessAdapter {
  const { scheduledEndMs } = options;
  const postEndAloneMs = options.postEndAloneMs ?? POST_SCHEDULED_END_ALONE_MS;
  const requiredRosterChecks = options.requiredRosterChecks ?? REQUIRED_ROSTER_EMPTY_CHECKS;

  let aloneSinceMs: number | null = null;
  let consecutiveEmptyRosterChecks = 0;

  return {
    name: 'scheduled-end-leave-guard',
    evaluate(snapshot: RemoteAudioActivitySnapshot, now: number, _windowMs: number): AlonenessVerdict {
      if (scheduledEndMs === undefined) return 'alone';
      if (!snapshot.available) {
        aloneSinceMs = null;
        consecutiveEmptyRosterChecks = 0;
        return 'unavailable';
      }

      // Before scheduled end: never leave on aloneness/participant count.
      if (now < scheduledEndMs) {
        aloneSinceMs = null;
        consecutiveEmptyRosterChecks = 0;
        return 'not-alone';
      }

      // Check if remote audio was heard recently (within postEndAloneMs) or roster shows others.
      const heardRecently =
        snapshot.lastRemoteAudioAt !== undefined && now - snapshot.lastRemoteAudioAt < postEndAloneMs;
      const otherParticipants = options.checkOtherParticipants?.();
      const hasOtherParticipants =
        (otherParticipants !== undefined && otherParticipants > 0) ||
        (snapshot.streamsConnected !== undefined && snapshot.streamsConnected > 0);

      if (heardRecently || hasOtherParticipants) {
        aloneSinceMs = null;
        consecutiveEmptyRosterChecks = 0;
        return 'not-alone';
      }

      if (aloneSinceMs === null) aloneSinceMs = now;
      consecutiveEmptyRosterChecks += 1;

      const decision = evaluateLeaveDecision({
        nowMs: now,
        scheduledEndMs,
        aloneSinceMs,
        consecutiveEmptyRosterChecks,
        postEndAloneMs,
        requiredRosterChecks,
      });

      return decision.shouldLeave ? 'alone' : 'not-alone';
    },
  };
}
