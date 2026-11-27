// Fixture tests for the cloud reply desk's rules (Core.js). Invented names and addresses only.
// Run: node --test cloud/apps-script/test     (tools/selftest.py runs it too)
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const C = require('../Core.js');
const CFG = require('../Config.js');

const FIX = JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', 'fixtures', 'slots.json'), 'utf8'));
const RULES = FIX.rules;
const ME = 'Manuel Suhrcke <outreach@180dc.example>';

function ours(body) { return { id: 'o1', from: ME, subject: 'A possible project', body: body || 'Dear team, ...', mine: true }; }
function theirs(id, body, from, extra) {
  return Object.assign({ id: id, from: from || 'Jan de Vries <jan@voorbeeld.nl>', subject: 'Re: A possible project', body: body, mine: false, headers: {} }, extra || {});
}
function decide(msgs, extra) {
  return C.decideThread(Object.assign({ messages: msgs, lang: 'en', holds: [], now: '2026-11-30T08:00', events: [], rules: RULES }, extra || {}));
}
const HELD = [
  { slot: '2026-12-01T10:00', state: 'offered' },
  { slot: '2026-12-01T14:00', state: 'offered' },
  { slot: '2026-12-03T10:00', state: 'offered' }
];

for (const c of FIX.cases) {
  test('slots: ' + c.name, () => {
    assert.deepEqual(C.earliestSlots(c.now, c.events, FIX.rules, c.n), c.expect);
  });
}

test('slots: two yeses in the same hour get different slots (the first offer is held as busy)', () => {
  const first = decide([ours(), theirs('a2', 'Yes, please send me a few times.')]);
  assert.equal(first.action, 'offer');
  const holds = first.slots.map((s) => ({ title: 'Hold: voorbeeld.nl', start: s, end: C.addMinutes(s, 30) }));
  const second = decide([ours(), theirs('b2', 'Sounds good, happy to have a call.', 'Els Bakker <els@proef.voorbeeld.nl>')], { events: holds, now: '2026-11-30T08:20' });
  assert.equal(second.action, 'offer');
  assert.equal(second.slots.filter((s) => first.slots.includes(s)).length, 0);
});

test('offer: "please share a few time options before Christmas" gets the 3 earliest slots', () => {
  const d = decide([ours(), theirs('a2', 'Hi Manuel,\n\nThanks for reaching out. Please share a few time options before Christmas.\n\nBest, Jan')]);
  assert.equal(d.action, 'offer');
  assert.deepEqual(d.slots, ['2026-11-30T14:00', '2026-11-30T15:00', '2026-12-01T09:30']);
});

test('offer: a yes with an unrelated "but" and an Outlook signature still gets the offer (shape of a real 26 Nov reply)', () => {
  const t = 'Dear Manuel,\n\nThank you for your message. We would be happy to arrange a short call to explore whether a ' +
    'collaboration could be a good fit. We already use several tools in our work, but we are open to seeing where your ' +
    'team might help. Please share a few time options that work for you before Christmas.\n\nRegards\n\nJan de Vries\n\n' +
    'Stichting Voorbeeld\n\nVerzonden vanuit Outlook voor iOS<https://aka.ms/x>';
  assert.equal(decide([ours(), theirs('a2', t)]).action, 'offer');
});

test('needs you: "next Wednesday" written on a Monday could be either week (shape of a real reply)', () => {
  const t = 'Hi Manuel,\n\nThank you for your message, would you be free for a call next Wednesday?\n\nMet vriendelijke groet/ Kind regards,\n\n' +
    'Els Bakker | Secretary\n+ 31 6 12345678\nVoorbeeldweg 4 | 2628 AA Delft';
  const d = decide([ours(), theirs('a2', t, 'Els Bakker <secretaris@voorbeeld.nl>')]);
  assert.equal(d.action, 'needs_you');
  assert.match(d.why, /wednesday/i);
});

test('needs you: a "not" in the sentence that asks for times still stops the draft', () => {
  assert.equal(decide([ours(), theirs('a2', 'Thanks. Please send me some times, but not on Mondays.')]).action, 'needs_you');
  assert.equal(decide([ours(), theirs('a2', 'Yes, but not now.')]).action, 'needs_you');
});

test('named day: a line starting with "Best" is not a sign-off, so its Tuesday is read and offered', () => {
  const d = decide([ours(), theirs('a2', 'Yes, a call sounds good.\nBest time for us would be Tuesday.\n\nBest,\nJan', undefined, { date: '2026-11-30T08:00' })]);
  assert.equal(d.action, 'offer');
  assert.ok(d.slots.every((s) => s.startsWith('2026-12-01')), d.slots.join(' '));
});

test('named day: "free for a call next Wednesday?" written on Wed 25 Nov gets 3 slots on Wed 2 Dec (Students4Sustainability)', () => {
  const t = 'Hi Manuel,\n\nThank you for your message, would you be free for a call next Wednesday?\n\n' +
    'Met vriendelijke groet/ Kind regards,\n\nEls Bakker | Secretary';
  const d = decide([ours(), theirs('a2', t, 'Els Bakker <els@voorbeeld.nl>', { date: '2026-11-25T14:02' })], { now: '2026-11-26T18:30' });
  assert.equal(d.action, 'offer');
  assert.equal(d.day, 'Wednesday 2 December');
  assert.deepEqual(d.slots, ['2026-12-02T09:30', '2026-12-02T11:00', '2026-12-02T14:00']);
  assert.match(C.renderOfferDay(CFG.templates.offer_day, 'Els', d.day, d.slots), /Thank you, Wednesday 2 December works well\./);
});

test('named day: "Thursday afternoon", "next week", and busy days', () => {
  const thu = decide([ours(), theirs('a2', 'Yes, Thursday afternoon would work best.', undefined, { date: '2026-11-30T08:00' })]);
  assert.equal(thu.action, 'offer');
  assert.deepEqual(thu.slots, ['2026-12-03T14:00', '2026-12-03T15:00', '2026-12-03T16:30']);
  const nw = decide([ours(), theirs('a2', 'Happy to have a call next week.', undefined, { date: '2026-11-25T14:00' })], { now: '2026-11-26T18:30' });
  assert.equal(nw.action, 'offer');
  assert.ok(nw.slots.every((s) => s >= '2026-11-30' && s < '2026-12-05'));
  const full = [{ title: 'Lectures', start: '2026-12-02T08:00', end: '2026-12-02T20:00' }];
  const busy = decide([ours(), theirs('a2', 'Would you be free for a call next Wednesday?', undefined, { date: '2026-11-25T14:00' })], { now: '2026-11-26T18:30', events: full });
  assert.equal(busy.action, 'needs_you');
  assert.match(busy.why, /no free slot on Wednesday 2 December/);
});

test('named time: a free time they propose is confirmed with the invite ready; a busy one goes to Manuel', () => {
  const t = 'Could we have the call on Wednesday 2 December at 10:00?';
  const ok = decide([ours(), theirs('a2', t, undefined, { date: '2026-11-26T09:00' })], { now: '2026-11-26T18:30' });
  assert.equal(ok.action, 'confirm');
  assert.equal(ok.proposed, true);
  assert.equal(ok.slot, '2026-12-02T10:00');
  const ev = [{ title: 'Exam', start: '2026-12-02T09:00', end: '2026-12-02T10:00' }];
  const no = decide([ours(), theirs('a2', t, undefined, { date: '2026-11-26T09:00' })], { now: '2026-11-26T18:30', events: ev });
  assert.equal(no.action, 'needs_you');
  assert.match(no.why, /busy/);
});

test('named day: anything it cannot pin down stays with Manuel', () => {
  for (const t of ['Yes, a call in January would be good.', 'A call on Wednesday after 3 pm works.', 'Wednesday or Thursday at 10 for a call?']) {
    const d = decide([ours(), theirs('a2', t, undefined, { date: '2026-11-26T09:00' })], { now: '2026-11-26T18:30' });
    assert.equal(d.action, 'needs_you', t + ' -> ' + d.action + ' ' + d.why);
  }
});

test('offer: a Dutch yes to a call', () => {
  assert.equal(decide([ours(), theirs('a2', 'Ja graag, een kennismakingsgesprek lijkt me goed.')]).action, 'offer');
});

test('offer: an out-of-office after their yes does not hide the yes', () => {
  const ooo = theirs('a3', 'I am out of the office until Monday.', 'Jan de Vries <jan@voorbeeld.nl>', { subject: 'Automatic reply: A possible project' });
  assert.equal(decide([ours(), theirs('a2', 'Yes, a call sounds good.'), ooo]).action, 'offer');
});

test('decline: a plain no-budget decline gets no draft and its holds are released', () => {
  const d = decide([ours(), theirs('a2', 'Thanks, but we have no budget for this at the moment.')], { holds: HELD });
  assert.equal(d.action, 'release');
});

test('opt-out: "no thanks" and "unsubscribe" are never answered', () => {
  assert.equal(decide([ours(), theirs('a2', 'No thanks.')]).action, 'release');
  assert.equal(decide([ours(), theirs('a2', 'unsubscribe')]).action, 'release');
  assert.equal(decide([ours(), theirs('a2', 'Please remove us from your list.')]).action, 'release');
});

test('ambiguous: a question, a condition or a vague answer gets no draft and is listed for Manuel', () => {
  const cases = [
    'Interesting. What would this cost us?',
    'Maybe in the new year.',
    'Yes, but only after the holidays.',
    'Is next Wednesday possible for you?',
    'Thanks for your email, I have forwarded it to our director.',
    'Can you send me more information first?'
  ];
  for (const t of cases) {
    const d = decide([ours(), theirs('a2', t)]);
    assert.equal(d.action, 'needs_you', t + ' -> ' + d.action);
    assert.equal(d.slots, undefined);
  }
});

test('pick: "Tuesday at 10" maps to the held Tue 10:00 slot', () => {
  const d = decide([ours(), theirs('a2', 'Yes'), ours('Would one of these times suit you?'), theirs('a4', 'Tuesday at 10 works for me.')], { holds: HELD });
  assert.equal(d.action, 'confirm');
  assert.equal(d.slot, '2026-12-01T10:00');
});

test('pick: other ways of naming one slot', () => {
  const said = {
    'The second option please.': '2026-12-01T14:00',
    'Let us do 2pm on Tuesday.': '2026-12-01T14:00',
    '3 December at 10:00 is fine.': '2026-12-03T10:00',
    'Donderdag om 10 uur past goed.': '2026-12-03T10:00',
    'Thursday works for us.': '2026-12-03T10:00'
  };
  for (const [t, slot] of Object.entries(said)) {
    const d = decide([ours(), theirs('a2', 'Yes'), ours('times'), theirs('a4', t)], { holds: HELD });
    assert.equal(d.action, 'confirm', t);
    assert.equal(d.slot, slot, t);
  }
});

test('pick: a day with two held slots, a time we did not offer, or a "not" is listed, never confirmed', () => {
  for (const t of ['Tuesday works.', 'Could we do Friday at 11 instead?', 'Tuesday at 10 does not work, sorry.', 'Great, thanks!']) {
    const d = decide([ours(), theirs('a2', 'Yes'), ours('times'), theirs('a4', t)], { holds: HELD });
    assert.equal(d.action, 'needs_you', t + ' -> ' + d.action);
  }
});

test('skip: an answered thread, a waiting draft, a German thread', () => {
  assert.equal(decide([ours(), theirs('a2', 'Yes please'), ours('times')]).action, 'skip');
  assert.equal(decide([ours(), theirs('a2', 'Yes please'), Object.assign(ours('draft'), { draft: true })]).action, 'skip');
  assert.equal(decide([ours(), theirs('a2', 'Ja, gerne ein Gespräch.')], { lang: 'de' }).action, 'needs_you');
});

test('skip: a bounce is released, never answered', () => {
  const b = theirs('a2', 'Delivery to the following recipient failed permanently: 5.1.1 user unknown', 'Mail Delivery Subsystem <mailer-daemon@googlemail.example>', { subject: 'Delivery Status Notification (Failure)' });
  assert.equal(decide([ours(), b]).action, 'release');
});

test('holds: an offered hold lapses after 48 h, a picked one waits for the invite, a past slot always lapses', () => {
  const made = Date.parse('2026-11-30T09:00:00Z');
  const holds = [
    { slot: '2026-12-03T10:00', state: 'offered', heldAt: '2026-11-30T09:00:00Z' },
    { slot: '2026-12-03T14:00', state: 'picked', heldAt: '2026-11-30T09:00:00Z' },
    { slot: '2026-11-30T09:30', state: 'offered', heldAt: '2026-11-30T09:00:00Z' }
  ];
  const at47 = C.lapsedHolds(holds, '2026-12-02T09:00', made + 47 * 3600000, 48);
  assert.deepEqual(at47.map((h) => h.slot), ['2026-11-30T09:30']);
  const at49 = C.lapsedHolds(holds, '2026-12-02T11:00', made + 49 * 3600000, 48);
  assert.deepEqual(at49.map((h) => h.slot), ['2026-12-03T10:00', '2026-11-30T09:30']);
});

test('first name only when the From line plainly carries one', () => {
  assert.equal(C.firstName('Jan de Vries <jan@voorbeeld.nl>'), 'Jan');
  assert.equal(C.firstName('"de Vries, Jan" <jan@voorbeeld.nl>'), 'Jan');
  assert.equal(C.firstName('J. de Vries <j.devries@voorbeeld.nl>'), '');
  assert.equal(C.firstName('Stichting Voorbeeld <info@voorbeeld.nl>'), '');
  assert.equal(C.firstName('Jan <info@voorbeeld.nl>'), '');
  assert.equal(C.firstName('Els Bakker <secretaris.x@gmail.example>'), 'Els');
  assert.equal(C.firstName('jan@voorbeeld.nl'), '');
  assert.equal(C.orgLabel('Jan de Vries <jan@voorbeeld.nl>'), 'voorbeeld.nl');
  assert.equal(C.orgLabel('Jan de Vries <jan.devries@gmail.example>'), 'Jan de Vries');
});

test('render: the offer lists one line per slot, "Hello," without a name, no dash, no unfilled slot', () => {
  const slots = ['2026-12-01T10:00', '2026-12-01T14:00', '2026-12-03T10:00'];
  const named = C.renderOffer(CFG.templates.offer, 'Jan', slots);
  assert.match(named, /^Hi Jan,/);
  assert.match(named, /- Tuesday 1 December at 10:00\n- Tuesday 1 December at 14:00\n- Thursday 3 December at 10:00/);
  const anon = C.renderOffer(CFG.templates.offer, '', slots);
  assert.match(anon, /^Hello,/);
  for (const t of [named, anon, C.renderConfirm(CFG.templates.confirm, 'Jan', slots[0])]) {
    assert.doesNotMatch(t, /[—–{}]/);
  }
  assert.match(C.renderConfirm(CFG.templates.confirm, 'Jan', slots[0]), /Tuesday 1 December at 10:00 it is/);
});

test('config: generated from tenant.yaml with the last call day and both templates', () => {
  assert.equal(CFG.rules.last_day, '2026-12-23');
  assert.ok(CFG.templates.offer.includes('{slots}') && CFG.templates.confirm.includes('{slot}'));
  assert.equal(CFG.sender.address, 'outreach@180dc.example');
});

// ---------------------------------------------------------------- the evening mail

test('evening: counts what needs Manuel, the drafts, the open holds and the calls, and lists tomorrow', () => {
  const mail = C.eveningDigest({
    now: '2026-12-01T19:30', rules: RULES,
    decisions: [
      { action: 'needs_you', why: 'no clear yes to a call', label: 'voorbeeld.nl', from: 'Jan de Vries', text: 'Thank you, but we already\n  have a system for this.', link: 'https://mail.example/t1' },
      { action: 'skip', why: 'a draft already waits in this thread', label: 'proef.nl' },
      { action: 'offer', why: 'yes', label: 'nieuw.nl' },
      { action: 'skip', why: 'answered: our message is the newest', label: 'stil.nl' },
      { action: 'release', why: 'opt_out', label: 'weg.nl' }
    ],
    holds: [
      { org: 'proef.nl', slot: '2026-12-03T10:00', state: 'offered' },
      { org: 'proef.nl', slot: '2026-12-03T15:00', state: 'offered' },
      { org: 'oud.nl', slot: '2026-12-01T09:00', state: 'offered' }
    ],
    events: [
      { title: 'Voorbeeld x 180 Degrees Consulting: 30-minute call', start: '2026-12-02T14:00', end: '2026-12-02T14:30' },
      { title: 'Proef x 180 Degrees Consulting: 30-minute call', start: '2026-11-30T09:00', end: '2026-11-30T09:30' },
      { title: 'Next week x 180 Degrees Consulting: 30-minute call', start: '2026-12-08T09:00', end: '2026-12-08T09:30' },
      { title: 'Dentist', start: '2026-12-02T09:00', end: '2026-12-02T10:00' },
      { title: 'Gone x 180 Degrees Consulting: 30-minute call', start: '2026-12-02T16:00', end: '2026-12-02T16:30', cancelled: true }
    ]
  });
  assert.equal(mail.subject, 'evening: 1 for you to answer, 0 sent by itself, 2 drafts, 2 holds, 1 call tomorrow');
  assert.ok(mail.body.includes('Replies only you can answer: 1\n  1. Jan de Vries (voorbeeld.nl)\n' +
    '     They wrote: "Thank you, but we already have a system for this."\n' +
    '     Not automatic because: no clear yes to a call\n     What to do: Read it. If it is a no: nothing to do'), mail.body);
  assert.match(mail.body, /https:\/\/mail\.example\/t1/);
  assert.match(mail.body, /nieuw\.nl \(offer, drafted on the next 10-minute run\)/);
  assert.match(mail.body, /proef\.nl: Wed 3 Dec 10:00, Wed 3 Dec 15:00|proef\.nl: .*10:00.*15:00/);
  assert.doesNotMatch(mail.body, /oud\.nl/);  // a hold whose slot has passed is not open
  assert.match(mail.body, /Calls booked this week: 2/);
  assert.match(mail.body, /Tomorrow \(Wednesday 2 December\): \n  14:00 Voorbeeld x 180/);
  assert.doesNotMatch(mail.body, /Dentist|Gone/);
});

test('evening: a quiet day says so, and there is no mail at the weekend', () => {
  const quiet = C.eveningDigest({ now: '2026-12-04T19:30', rules: RULES, decisions: [], holds: [], events: [] });
  assert.equal(quiet.subject, 'evening: 0 for you to answer, 0 sent by itself, 0 drafts, 0 holds, no call tomorrow');
  assert.match(quiet.body, /no calls/);
  assert.equal(C.eveningDigest({ now: '2026-12-05T19:30', rules: RULES, decisions: [], holds: [], events: [] }), null);
});

test('next step: every reason the desk leaves to Manuel gets a plain instruction', () => {
  assert.match(C.nextStep('no clear yes to a call'), /If it is a no: nothing to do/);
  assert.match(C.nextStep('asks: what does it cost?'), /asked something/);
  assert.match(C.nextStep('they proposed Sat 5 Dec 10:00, which is not a call day'), /cannot match/);
  assert.match(C.nextStep('German thread: there is no German reply template'), /German/);
  assert.match(C.nextStep('something new'), /Open the thread/);
});

// ---------------------------------------------------------------- reply-to-send: Manuel answers the ping

const NOW = '2026-11-26T21:00';  // a Thursday evening
test('command: "send" and its variants send; a quoted ping below does not count', () => {
  for (const t of ['send', 'Send it', 'ok', 'yes, go ahead', 'book']) assert.deepEqual(C.parseCommand(t, NOW), { action: 'send' }, t);
  assert.deepEqual(C.parseCommand('send\n\nOn Thu, 26 Nov 2026 at 20:00 180DC reply desk <m@x.org> wrote:\n> Reply "cancel" or Thu 14:00', NOW), { action: 'send' });
});
test('command: times replace the offer; the day carries over and "today" times already past are next week', () => {
  assert.deepEqual(C.parseCommand('Thu 14:00', NOW), { action: 'times', slots: ['2026-12-03T14:00'] });
  assert.deepEqual(C.parseCommand('ok but make it fri 10:00 or 15:30', NOW), { action: 'times', slots: ['2026-11-27T10:00', '2026-11-27T15:30'] });
  assert.deepEqual(C.parseCommand('3 Dec 10am, 4 dec 2pm', NOW), { action: 'times', slots: ['2026-12-03T10:00', '2026-12-04T14:00'] });
  assert.deepEqual(C.parseCommand('tomorrow 9:30', NOW), { action: 'times', slots: ['2026-11-27T09:30'] });
  assert.deepEqual(C.parseCommand('woensdag 11.00', NOW), { action: 'times', slots: ['2026-12-02T11:00'] });
});
test('command: unclear answers and cancel never send', () => {
  assert.equal(C.parseCommand('14:00', NOW).action, 'unclear');           // no day
  assert.equal(C.parseCommand('maybe later', NOW).action, 'unclear');
  assert.equal(C.parseCommand('', NOW).action, 'unclear');
  assert.match(C.parseCommand('today 10:00', NOW).why, /in the past/);     // never silently moved to another day
  assert.deepEqual(C.parseCommand('cancel', NOW), { action: 'cancel' });
  assert.deepEqual(C.parseCommand("don't send", NOW), { action: 'cancel' });
  assert.deepEqual(C.parseCommand('no, wait', NOW), { action: 'cancel' });
});
test('command: only Manuel, verified by Gmail, answering a fresh open request', () => {
  const ok = { from: 'me@gmail.example', pingTo: 'me@gmail.example', auth: 'mx.google.com; dkim=pass header.i=@gmail.com; dmarc=pass (p=NONE) header.from=gmail.com', token: { thread: 't1' }, ageHours: 2, maxHours: 48 };
  assert.equal(C.commandRefusal(ok), '');
  assert.match(C.commandRefusal(Object.assign({}, ok, { from: 'other@gmail.example' })), /not from/);
  assert.match(C.commandRefusal(Object.assign({}, ok, { auth: 'spf=softfail; dmarc=fail' })), /could not confirm/);
  assert.match(C.commandRefusal(Object.assign({}, ok, { token: null })), /no open request/);
  assert.match(C.commandRefusal(Object.assign({}, ok, { ageHours: 49 })), /older than 48 h/);
});

// ---- the one reminder when an offer of times goes unanswered (Manuel 2026-11-27)
const OFFER_BODY = 'Hi Jan,\n\nThank you, I would be glad to talk. Would one of these times suit you?\n\n- Tuesday 1 December at 10:00\n\nOnce you pick one, I will send a calendar invite with a Google Meet link.\n\nKind regards,\nManuel';
function thread(offerDate) {
  return [
    { mine: true, date: '2026-11-23T10:00', body: 'Dear team, ...' },
    { mine: false, date: '2026-11-25T14:02', body: 'Yes, happy to talk.' },
    { mine: true, date: offerDate || '2026-11-25T21:28', body: OFFER_BODY }
  ];
}
const NR = (extra) => C.nudgeRefusal(Object.assign({ messages: thread(), now: '2026-11-30T09:10', rules: RULES, after: 2 }, extra || {}));

test('reminder: offer Wed evening, no answer Thu and Fri -> due Monday 09:10', () => {
  assert.equal(NR(), '');
});
test('reminder: not on Friday (only one full working day since Wednesday)', () => {
  assert.match(NR({ now: '2026-11-27T10:00' }), /only 1 full working day/);
});
test('reminder: not at the weekend, not before 09:00, not twice', () => {
  assert.match(NR({ now: '2026-11-28T10:00' }), /not a working day/);
  assert.match(NR({ now: '2026-11-30T08:30' }), /outside/);
  assert.match(NR({ nudged: true }), /already reminded/);
});
test('reminder: never when they wrote after our offer, or our newest message is not an offer', () => {
  const m = thread().concat([{ mine: false, date: '2026-11-26T09:00', body: 'Let me check with the board.' }]);
  assert.match(NR({ messages: m }), /not the newest/);
  const cold = [{ mine: true, date: '2026-11-20T10:00', body: 'Dear team, would a short call work?' }];
  assert.match(NR({ messages: cold }), /not an offer/);
});
test('reminder: our own reminder does not count as an offer (so never a second one)', () => {
  const r = C.renderNudge('Jan', 'https://calendar.app.google/x');
  const m = thread().concat([{ mine: true, date: '2026-11-30T09:10', body: r }]);
  assert.match(NR({ messages: m, now: '2026-12-03T10:00' }), /not an offer/);
  assert.match(r, /^Hi Jan,/);
  assert.match(r, /calendar\.app\.google\/x/);
  assert.match(C.renderNudge('', 'L'), /^Hello,/);
});
test('reminder: working days between Wed and Mon are Thu and Fri', () => {
  assert.equal(C.workdaysBetween('2026-11-25T21:28', '2026-11-30T09:00'), 2);
});
test('evening: lists what was sent by itself', () => {
  const m = C.eveningDigest({ decisions: [], holds: [], events: [], now: '2026-11-30T19:30', rules: RULES,
    auto: ['Mon 10:12  offer SENT to voorbeeld.nl: Tue 1 Dec 10:00'] });
  assert.match(m.subject, /1 sent by itself/);
  assert.match(m.body, /Sent by itself since the last evening mail: 1\n  Mon 10:12  offer SENT/);
});

test('opt-out: a bare "no" above a phone signature or a quote header (shapes of two real 27 Nov replies)', () => {
  const m = (body) => C.classifyMessage({ from: 'Anne <anne@voorbeeld.fi>', subject: 'RE: A possible project', body: body, headers: {} });
  assert.equal(m('No\n\nVerzonden vanuit Outlook voor iOS<https://aka.ms/x>\n________________________________'), 'opt_out');
  assert.equal(m('no\n\n-----Alkuperäinen viesti-----\nLähettäjä: Manuel'), 'opt_out');
  assert.equal(m('No problem, Tuesday works for us.'), 'human');
});
