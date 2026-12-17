/** Deterministic unit tests for NOTETAKER-ROBUST-01 lobby & leave-decision policy. */
import assert from 'node:assert/strict';
import {
  createRemoteAudioActivityTap,
  createSilenceAlonenessSource,
  deafCaptureGuardAdapter,
  silenceAlonenessAdapter,
} from './aloneness.js';
import {
  DEFAULT_LOBBY_DISPLAY_NAME,
  MIN_LOBBY_WAIT_MS,
  POST_SCHEDULED_END_ALONE_MS,
  REQUIRED_ROSTER_EMPTY_CHECKS,
  createScheduledEndLeaveGuardAdapter,
  evaluateLeaveDecision,
  resolveLobbyDisplayName,
  resolveLobbyTimeoutMs,
  resolveScheduledEndMs,
} from './leave-policy.js';

let passed = 0;
function test(name: string, fn: () => void): void {
  fn();
  passed += 1;
  console.log(`  PASS ${name}`);
}

console.log('leave-policy.test.ts');

// ── Acceptance 3a: Lobby display name ────────────────────────────────────────────────────────────
test('3a: defaults empty, Vexa Join Layer, and Claude AI SC to lobby display name', () => {
  assert.equal(resolveLobbyDisplayName(undefined, {}), DEFAULT_LOBBY_DISPLAY_NAME);
  assert.equal(resolveLobbyDisplayName('', {}), DEFAULT_LOBBY_DISPLAY_NAME);
  assert.equal(resolveLobbyDisplayName('Vexa Join Layer', {}), DEFAULT_LOBBY_DISPLAY_NAME);
  assert.equal(resolveLobbyDisplayName('Claude AI SC', {}), DEFAULT_LOBBY_DISPLAY_NAME);
  assert.equal(DEFAULT_LOBBY_DISPLAY_NAME, "Claude AI SC (Suhail's note taker)");
});

test('3a: respects BOT_LOBBY_DISPLAY_NAME env override and custom names', () => {
  assert.equal(
    resolveLobbyDisplayName('Claude AI SC', { BOT_LOBBY_DISPLAY_NAME: 'Custom Lobby Bot' }),
    'Custom Lobby Bot',
  );
  assert.equal(resolveLobbyDisplayName('Guest Custom Name', {}), 'Guest Custom Name');
});

// ── Acceptance 3: Lobby wait until scheduled end (not 900 s) ─────────────────────────────────────
test('3: waits in lobby until scheduled end even when > 900s (e.g. 45 min)', () => {
  const nowMs = Date.parse('2026-12-17T10:00:00Z');
  const scheduledEndMs = Date.parse('2026-12-17T10:45:00Z'); // 45 min = 2,700,000 ms
  const timeout = resolveLobbyTimeoutMs({
    scheduledEndMs,
    explicitWaitingRoomTimeoutMs: 900_000,
    nowMs,
  });
  assert.equal(timeout, 45 * 60 * 1000);
});

test('3: enforces MIN_LOBBY_WAIT_MS floor when already near or past scheduled end', () => {
  const nowMs = Date.parse('2026-12-17T10:45:00Z');
  const scheduledEndMs = Date.parse('2026-12-17T10:45:10Z');
  assert.equal(resolveLobbyTimeoutMs({ scheduledEndMs, nowMs }), MIN_LOBBY_WAIT_MS);
});

test('3: falls back to explicitWaitingRoomTimeoutMs when scheduledEndMs is unset', () => {
  assert.equal(resolveLobbyTimeoutMs({ explicitWaitingRoomTimeoutMs: 900_000 }), 900_000);
});

test('3: resolveScheduledEndMs parses ISO strings and epoch ms from inv or env', () => {
  const iso = '2026-12-17T12:30:00Z';
  assert.equal(resolveScheduledEndMs({ scheduledEnd: iso }, {}), Date.parse(iso));
  assert.equal(resolveScheduledEndMs(undefined, { BOT_SCHEDULED_END: iso }), Date.parse(iso));
  assert.equal(resolveScheduledEndMs(undefined, { MEETING_SCHEDULED_END: String(Date.parse(iso)) }), Date.parse(iso));
});

// ── Acceptance 4: Never false-leave ──────────────────────────────────────────────────────────────
test('4: explicit callEnded or botRemoved always leaves immediately even before scheduled end', () => {
  const scheduledEndMs = 1_000_000;
  const ended = evaluateLeaveDecision({
    nowMs: 500_000,
    callEnded: true,
    scheduledEndMs,
    aloneSinceMs: null,
    consecutiveEmptyRosterChecks: 0,
  });
  assert.deepEqual(ended, { shouldLeave: true, reason: 'call_ended' });

  const removed = evaluateLeaveDecision({
    nowMs: 500_000,
    botRemoved: true,
    scheduledEndMs,
    aloneSinceMs: null,
    consecutiveEmptyRosterChecks: 0,
  });
  assert.deepEqual(removed, { shouldLeave: true, reason: 'removed' });
});

test('4: participantCount=1 or 0 alone NEVER triggers leave before scheduled end', () => {
  const scheduledEndMs = 1_000_000;
  for (const count of [0, 1]) {
    const decision = evaluateLeaveDecision({
      nowMs: 999_000,
      scheduledEndMs,
      participantCount: count,
      aloneSinceMs: 100_000,
      consecutiveEmptyRosterChecks: 10,
    });
    assert.deepEqual(decision, { shouldLeave: false, reason: 'before_scheduled_end' });
  }
});

test('4: after scheduled end, pre-end silence does not trigger immediate leave (needs 5 min post-end)', () => {
  const scheduledEndMs = 1_000_000;
  const decision = evaluateLeaveDecision({
    nowMs: scheduledEndMs + POST_SCHEDULED_END_ALONE_MS - 1,
    scheduledEndMs,
    participantCount: 1,
    aloneSinceMs: 100_000, // silent since long before scheduled end
    consecutiveEmptyRosterChecks: 5,
  });
  assert.deepEqual(decision, { shouldLeave: false, reason: 'post_end_grace_active' });
});

test('4: after scheduled end + 5 min alone, requires 3 consecutive empty roster checks', () => {
  const scheduledEndMs = 1_000_000;
  const afterFiveMin = scheduledEndMs + POST_SCHEDULED_END_ALONE_MS;

  for (const checks of [0, 1, 2]) {
    const d = evaluateLeaveDecision({
      nowMs: afterFiveMin,
      scheduledEndMs,
      participantCount: 1,
      aloneSinceMs: scheduledEndMs,
      consecutiveEmptyRosterChecks: checks,
    });
    assert.deepEqual(d, { shouldLeave: false, reason: 'roster_checks_incomplete' });
  }

  const ok = evaluateLeaveDecision({
    nowMs: afterFiveMin,
    scheduledEndMs,
    participantCount: 1,
    aloneSinceMs: scheduledEndMs,
    consecutiveEmptyRosterChecks: REQUIRED_ROSTER_EMPTY_CHECKS,
  });
  assert.deepEqual(ok, { shouldLeave: true, reason: 'post_end_alone_verified' });
});

// ── Integration: createScheduledEndLeaveGuardAdapter with createSilenceAlonenessSource ───────────
test('4: scheduled-end guard holds during meeting and leaves only after end + 5 min + 3 checks', () => {
  let now = 1_000_000;
  const scheduledEndMs = now + 30 * 60 * 1000; // 30 min meeting
  let otherParticipants = 0; // simulates buggy Teams detector seeing 0 others / 1 total
  let tickFn: (() => void) | undefined;

  const activity = createRemoteAudioActivityTap({ now: () => now });
  activity.ready();

  const guard = createScheduledEndLeaveGuardAdapter({
    scheduledEndMs,
    checkOtherParticipants: () => otherParticipants,
  });

  let fired = 0;
  const source = createSilenceAlonenessSource({
    activity,
    windowMs: 60_000, // 1 min silence window — would false-leave without guard!
    adapters: [silenceAlonenessAdapter, deafCaptureGuardAdapter, guard],
    now: () => now,
    setInterval: (cb) => { tickFn = cb; return 1; },
    clearInterval: () => {},
    log: () => {},
  });

  source.onAlone(() => { fired += 1; });

  // 20 minutes into the meeting, silent, 0 others detected -> MUST NOT LEAVE
  now += 20 * 60 * 1000;
  tickFn?.();
  assert.equal(fired, 0, 'must not leave before scheduled end');

  // At scheduled end: check #1 (aloneSinceMs starts now)
  now = scheduledEndMs;
  tickFn?.();
  assert.equal(fired, 0, 'must not leave at scheduled end + 0s');

  // At scheduled end + 4m59s: check #2 -> still in 5 min grace
  now = scheduledEndMs + POST_SCHEDULED_END_ALONE_MS - 1_000;
  tickFn?.();
  assert.equal(fired, 0, 'must not leave before 5 continuous minutes after scheduled end');

  // If someone appears on roster, resets aloneness!
  otherParticipants = 1;
  now = scheduledEndMs + POST_SCHEDULED_END_ALONE_MS;
  tickFn?.();
  assert.equal(fired, 0, 'must reset when another participant is present');

  // Alone again: check #1 at t0, check #2 at t0+3m, check #3 at t0+5m -> LEAVES
  otherParticipants = 0;
  const t0 = now + 1_000;
  now = t0;
  tickFn?.();
  assert.equal(fired, 0, 'check #1 after reset');

  now = t0 + 3 * 60 * 1000;
  tickFn?.();
  assert.equal(fired, 0, 'check #2 after reset');

  now = t0 + POST_SCHEDULED_END_ALONE_MS;
  tickFn?.();
  assert.equal(fired, 1, 'check #3 at +5m must trigger leave');
});

console.log(`ALL ${passed} leave-policy tests passed.`);
