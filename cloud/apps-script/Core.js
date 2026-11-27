/**
 * Reply desk, cloud side: the pure rules. No Google call in this file, so node tests it with fixtures
 * (cloud/apps-script/test/core.test.js, run by tools/selftest.py). Zero LLM tokens.
 *
 * Times are naive wall-clock strings in the tenant's time zone ("2026-12-01T10:00"; a day is "2026-12-01").
 * Main.js converts at the edge. Naive strings of one format compare correctly as plain strings.
 *
 * What this decides, per outreach thread with a new message from them:
 *   bounce, auto-reply, opt-out, decline -> never answered (holds of that thread are released)
 *   they picked one of the slots we hold for them -> confirmation draft + invite prepared
 *   clear yes / "send me times", nothing else -> offer draft with the earliest free slots
 *   a question, a constraint (a day, a month, "but"), anything unclear -> no draft, Manuel is pinged
 */

var CORE_DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];

// ---------------------------------------------------------------- naive time helpers

function pad2_(n) { return (n < 10 ? '0' : '') + n; }

function naiveToMs(naive) {
  var m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(naive);
  if (!m) throw new Error('not a naive time: ' + naive);
  return Date.UTC(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0));
}

function msToNaive(ms) {
  var d = new Date(ms);
  return d.getUTCFullYear() + '-' + pad2_(d.getUTCMonth() + 1) + '-' + pad2_(d.getUTCDate()) +
    'T' + pad2_(d.getUTCHours()) + ':' + pad2_(d.getUTCMinutes());
}

function addMinutes(naive, minutes) { return msToNaive(naiveToMs(naive) + minutes * 60000); }
function dayOf(naive) { return naive.slice(0, 10); }
function hmOf(naive) { return naive.slice(11, 16); }
function nextDay(day) { return dayOf(msToNaive(naiveToMs(day) + 86400000)); }
function weekdayOf(naive) { return CORE_DAYS[(new Date(naiveToMs(naive)).getUTCDay() + 6) % 7]; }
function hmToMin(hm) { return (+hm.slice(0, 2)) * 60 + (+hm.slice(3, 5)); }

var LONG_DAYS = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };
var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

/** "Tuesday 1 December at 10:00" */
function formatSlotLong(naive) {
  return LONG_DAYS[weekdayOf(naive)] + ' ' + (+naive.slice(8, 10)) + ' ' + MONTHS[+naive.slice(5, 7) - 1] + ' at ' + hmOf(naive);
}

/** "Tue 1 Dec 10:00" */
function formatSlotShort(naive) {
  var d = LONG_DAYS[weekdayOf(naive)].slice(0, 3);
  return d + ' ' + (+naive.slice(8, 10)) + ' ' + MONTHS[+naive.slice(5, 7) - 1].slice(0, 3) + ' ' + hmOf(naive);
}

// ---------------------------------------------------------------- slots

/** Call starts from the rules, today until last_day, outside the avoid windows. */
function candidateSlots(now, rules) {
  var out = [];
  var last = rules.last_day || dayOf(addMinutes(now, (rules.horizon_days || 30) * 1440));
  var starts = (rules.preferred_starts || []).slice().sort();
  for (var d = dayOf(now); d <= last; d = nextDay(d)) {
    var wd = weekdayOf(d);
    if ((rules.days || []).indexOf(wd) < 0) continue;
    for (var i = 0; i < starts.length; i++) {
      var s = d + 'T' + starts[i];
      var e = addMinutes(s, rules.minutes);
      if (starts[i] < rules.start || dayOf(e) !== d || hmOf(e) > rules.end) continue;
      var clash = (rules.avoid || []).some(function (w) {
        return w.day === wd && starts[i] < w.to && w.from < hmOf(e);
      });
      if (!clash) out.push(s);
    }
  }
  return out;
}

/** The moment `hours` working hours (inside the rules' days and start-end window) after now. */
function workingHoursFrom(now, rules, hours) {
  var left = hours * 60;
  var t = now;
  for (var guard = 0; guard < 60; guard++) {
    var d = dayOf(t);
    if ((rules.days || []).indexOf(weekdayOf(d)) >= 0) {
      var from = t > d + 'T' + rules.start ? t : d + 'T' + rules.start;
      var to = d + 'T' + rules.end;
      if (from < to) {
        var avail = (naiveToMs(to) - naiveToMs(from)) / 60000;
        if (avail >= left) return addMinutes(from, left);
        left -= avail;
      }
    }
    t = nextDay(d) + 'T00:00';
  }
  throw new Error('working hours never reached: check the rules');
}

var NO_CALLS = /\bno calls?\b/i;

/**
 * Busy windows from calendar events, both calendars and the holds alike.
 * Busy means busy: every timed event blocks, tentative or marked free, except one Manuel declined or a
 * cancelled one. An all-day event blocks its days only when its title says "no calls".
 * Event: {title, start, end} (timed, naive) or {title, date, end_date} (all-day, end exclusive),
 * plus optional declined, cancelled.
 */
function busyWindows(events) {
  var out = [];
  (events || []).forEach(function (e) {
    if (e.cancelled || e.declined) return;
    if (e.date) {
      if (NO_CALLS.test(e.title || '')) out.push([e.date + 'T00:00', (e.end_date || nextDay(e.date)) + 'T00:00']);
      return;
    }
    if (e.start && e.end) out.push([e.start, e.end]);
  });
  return out;
}

/** Free when the call plus buffer_minutes on each side touches no busy window. */
function isFree(slot, minutes, busy, buffer) {
  var from = addMinutes(slot, -(buffer || 0));
  var end = addMinutes(slot, minutes + (buffer || 0));
  return !busy.some(function (b) { return b[0] < end && from < b[1]; });
}

function isMorning(slot, rules) { return hmOf(slot) < (rules.afternoon_from || '12:00'); }

function validPicks_(picks, rules, maxPerDay) {
  var byDay = {};
  for (var i = 0; i < picks.length; i++) {
    var d = dayOf(picks[i]);
    byDay[d] = (byDay[d] || []).concat([picks[i]]);
    if (byDay[d].length > (maxPerDay || rules.max_per_day || 2)) return false;
  }
  var gap = rules.same_day_gap_minutes || 0;
  for (var day in byDay) {
    var xs = byDay[day];
    for (var a = 0; a < xs.length; a++) for (var b = a + 1; b < xs.length; b++) {
      if (Math.abs(hmToMin(hmOf(xs[a])) - hmToMin(hmOf(xs[b]))) < gap) return false;
    }
  }
  return true;
}

/**
 * The n earliest free slots: never sooner than min_working_hours working hours from now, never after
 * last_day, at most max_per_day on one day (same_day_gap_minutes apart), and at least one morning and one
 * afternoon slot when the free slots allow it (the latest pick gives way).
 */
function earliestSlots(now, events, rules, n, only) {
  // only (optional): {days: ['2026-12-02', ...], part: 'am'|'pm'} when they named a day; up to 3 a day then.
  var busy = busyWindows(events);
  var floor = workingHoursFrom(now, rules, rules.min_working_hours || 0);
  var free = candidateSlots(now, rules).filter(function (s) {
    if (only && only.days && only.days.indexOf(dayOf(s)) < 0) return false;
    if (only && only.part && isMorning(s, rules) !== (only.part === 'am')) return false;
    return s >= floor && isFree(s, rules.minutes, busy, rules.buffer_minutes);
  });
  var cap = only && only.days ? Math.max(rules.max_per_day || 2, 3) : null;
  var picks = [];
  for (var i = 0; i < free.length && picks.length < n; i++) {
    if (validPicks_(picks.concat([free[i]]), rules, cap)) picks.push(free[i]);
  }
  if (picks.length >= 2 && !(only && only.part)) {
    var am = picks.some(function (s) { return isMorning(s, rules); });
    var pm = picks.some(function (s) { return !isMorning(s, rules); });
    if (!(am && pm)) {
      var wantMorning = !am;
      for (var j = 0; j < free.length; j++) {
        var s = free[j];
        if (isMorning(s, rules) !== wantMorning || picks.indexOf(s) >= 0) continue;
        var trial = picks.slice(0, -1).concat([s]);
        if (validPicks_(trial, rules, cap)) { picks = trial; break; }
      }
    }
  }
  return picks.sort();
}

// ---------------------------------------------------------------- reading a message (ported from gmail_draft.py)

var AUTO_SUBJECT = /automatic reply|auto(matic)?[- ]?reply|out of (the )?office|out-of-office|afwezig|automatisch antwoord|abwesenheit|automatische antwort|vacation|holiday|vakantie|urlaub|delivery status|undeliverable|niet bezorgd|unzustellbar|nicht im b(ü|ue|u)ro|au(ss|ß)er haus|away from (the )?office|r(é|e)ponse automatique|absence du bureau|fuera de (la )?oficina|risposta automatica|nieobecno/i;
var OPT_OUT_PHRASE = /not interested|no interest|no thank|geen interesse|kein interesse|unsubscribe|uitschrijven|afmelden|abmelden|remove (me|us)|take (me|us) off|do not (contact|email|write)|don't (contact|email|write)|niet (meer )?(mailen|benaderen)|nicht mehr (kontaktieren|schreiben|anschreiben)|stop (e-?mailing|mailing|contacting|sending|writing)|no longer wish to (receive|be contacted)|opt (me|us) out|keine (weiteren )?(e-?mails|nachrichten)|geen (verdere )?(e-?)?mails meer/i;
var OPT_OUT_SHORT = /^\s*(no|nee|nein|stop|nope)\b[\s.!,]*(thanks?|thank you|bedankt|danke)?[\s.!]*$/i;
// A bare "no" followed only by a phone signature or a quote header ("No\n\nVerzonden vanuit Outlook", "no\n-----Alkuperäinen viesti").
var OPT_OUT_BARE = /^\s*(no|nee|nein|nope|stop)[\s.!,]*(thanks?|thank you|bedankt|danke)?[\s.!,]*(-{3,}|_{3,}|(sent from|verzonden (vanaf|vanuit|met)|von meinem|get outlook)\b)/i;
var UNSUBSCRIBE_ONLY = /^\s*((re|aw|fw|fwd|antw)\s*:\s*)*(unsubscribe|uitschrijven|afmelden|abmelden)[\s.!]*$/i;
var BOUNCE_FROM = /mailer-daemon|postmaster|mail delivery (subsystem|system)|microsoftexchange/i;
var BOUNCE_SUBJECT = /^\s*(undeliverable|undelivered mail|delivery status notification|delivery has failed|mail delivery failed|returned mail|failure notice|address not found|message blocked|unzustellbar|nicht zustellbar|onbestelbaar|niet bezorgd|kan niet worden bezorgd)/i;
var DELAY = /\(delay\)|\bdelayed\b|will (retry|keep trying)|has not (yet )?been delivered yet|vertraagd|verz(ö|oe)gert|\b4\.\d{1,3}\.\d{1,3}\b/i;
var PERMANENT = /\b5\.\d{1,3}\.\d{1,3}\b|does not exist|doesn'?t exist|user unknown|unknown user|no such user|address not found|permanent|bestaat niet|existiert nicht/i;
var ACK_AUTOMATED = /this is an automat(ed|ic) (message|response|reply|e-?mail)|automatically generated|automatisch (gegenereerd|generiert|erstellt)|(please )?do not reply to this (e-?mail|message)|(dit|deze) (e-?mail|bericht) (kunt u )?niet beantwoorden|nicht auf diese (e-?mail|nachricht) antworten/i;
var ACK_TICKET = /(ticket|case|request|reference|referentie|aanvraag|zaak|vorgang)\s*(number|no\.?|nummer|nr\.?|id|#)\s*[:#]?\s*[\w-]*\d/i;
var ACK_RECEIPT = /received your|has been received|in goede orde ontvangen|hebben (uw|je) .{0,20}ontvangen|haben ihre .{0,20}erhalten|ist (bei uns )?eingegangen|as soon as possible|zo snel mogelijk|so schnell wie m(ö|oe)glich/i;
var NOREPLY_FROM = /no-?reply|do-?not-?reply/i;
var PERSONAL = /(^|[^\w'])(i|i'm|i'd|i'll|i've|ik|ich|my|mijn|mein|meine)(?![\w'])/i;
var DECLINE = /no budget|geen (enkel |enig )?budget|kein (eigenes )?budget|no capacity|geen capaciteit|keine kapazit|geen behoefte|kein bedarf|no need for|niet nodig|not (a|the right) fit|past (nu |op dit moment )?niet|not for us|niet voor ons|nicht f(ü|ue)r uns|we('ll| will) pass|not at this (time|moment)|op dit moment niet|momenteel niet|derzeit nicht|not interested at (this|the) (time|moment)/i;
var STILL_OPEN = /als er (nog )?(wel )?interesse|lees ik (het )?graag|if (you are|you're) still interested|let me know if|happy to hear|falls (sie )?(noch |weiterhin )?interesse|h(ö|oe)re (gerne|gern) von/i;
var QUOTE_START = /\s(On|Op|Am|Le) .{5,80}(wrote|schreef|schrieb|a écrit)\s?:|-----Original|Von: |From: /i;
var QUOTE_MORE = /-{2,}\s*(oorspronkelijk bericht|original message|urspr(ü|ue)ngliche nachricht)|^[^\n]*(bericht|message|nachricht)\s*-{3,}|^\s*(van|von|from):\s.+$|^\s*(op|on|am|le)\s.{5,120}(schreef|wrote|schrieb|a écrit)\b[^\n]*:\s*$/im;

/** Their own words: quoted lines and everything from the quote header on are cut. */
function stripQuote(raw) {
  var text = raw || '';
  var m = QUOTE_MORE.exec(text);
  if (m) text = text.slice(0, m.index);
  text = ' ' + text.split(/\r?\n/).filter(function (ln) { return ln.replace(/^\s+/, '').charAt(0) !== '>'; }).join('\n');
  var q = QUOTE_START.exec(text);
  if (q) text = text.slice(0, q.index);
  return text.replace(/\r/g, '').replace(/\n\s*\n(\s*\n)+/g, '\n\n').trim();
}

/** bounce | auto | opt_out | human, for one message not written by us. msg: {from, subject, body, headers}. */
function classifyMessage(msg) {
  var frm = (msg.from || '').toLowerCase();
  var subject = msg.subject || '';
  var h = msg.headers || {};
  var body = stripQuote(msg.body || '');
  var head = body.slice(0, 200);
  if (BOUNCE_FROM.test(frm) || h['x-failed-recipients'] || BOUNCE_SUBJECT.test(subject)) {
    var t = subject + ' ' + head;
    return DELAY.test(t) && !PERMANENT.test(t) ? 'auto' : 'bounce';
  }
  if (UNSUBSCRIBE_ONLY.test(subject) || UNSUBSCRIBE_ONLY.test(head)) return 'opt_out';
  var auto = (h['auto-submitted'] || '').toLowerCase();
  var prec = (h['precedence'] || '').toLowerCase();
  if ((auto && auto !== 'no') || h['x-autoreply'] || h['x-autorespond'] ||
      ['auto_reply', 'bulk', 'junk'].indexOf(prec) >= 0 || AUTO_SUBJECT.test(subject)) return 'auto';
  if (OPT_OUT_SHORT.test(head) || OPT_OUT_BARE.test(head) || OPT_OUT_PHRASE.test(head)) return 'opt_out';
  if (body.indexOf('?') < 0 && !PERSONAL.test(body) &&
      (ACK_AUTOMATED.test(subject + ' ' + body) || NOREPLY_FROM.test(frm) ||
       (ACK_TICKET.test(subject + ' ' + body) && ACK_RECEIPT.test(subject + ' ' + body)))) return 'auto';
  return 'human';
}

function isDecline(text) {
  return !!text && text.indexOf('?') < 0 && DECLINE.test(text) && !STILL_OPEN.test(text);
}

// ---------------------------------------------------------------- what a human reply asks for

var NEGATION = /\b(not|no|niet|geen|nicht|kein|keine|unfortunately|helaas|leider|however|but|maar|aber|echter|jedoch|cannot|nobody|niemand)\b|n't\b/i;
// "before Christmas" is a constraint every offered slot meets (the last call day is before the break).
var MET_CONSTRAINT = /\b(before|voor|vor)\s+(the\s+|de\s+|het\s+|den\s+)?(christmas|xmas|kerst(mis)?|weihnachten|holidays|break|kerstvakantie|feestdagen|feiertagen|end of (the )?year|eind(e)? van het jaar|jahresende|jaareinde)\b/gi;
var TIME_CONSTRAINT = /\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|mornings?|afternoons?|evenings?|ochtend|middag|avond|vormittags?|nachmittags?|abends?|week|weeks|weken|woche|wochen|weekend|january|february|march|april|june|july|august|september|october|november|december|januari|februari|maart|juni|juli|augustus|oktober|januar|februar|m(ä|ae)rz|juni|dezember|tomorrow|today|tonight|vandaag|heute|morgen|next year|new year|nieuwe jaar|volgend jaar|n(ä|ae)chstes jahr|after|vanaf|until|bis|2027)\b|\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s?(am|pm|uur|h)\b|\b\d{1,2}[\/-]\d{1,2}\b|\b\d{1,2}(st|nd|rd|th|e)?\s+(jan|feb|mar|apr|mei|may|jun|jul|aug|sep|oct|okt|nov|dec|dez)/i;
var ASK_TIMES = [
  /\b(share|send|give|propose|suggest|offer|stuur|stuurt|sturen|geef|geeft|stel|stelt|voorstellen|schicken|schick|senden|nennen|nenn|mail)\b[^.?!\n]{0,40}\b(times?|time ?options|time ?slots?|slots?|moments?|momenten|tijden|tijdstippen|tijdsloten|dates|data|options|opties|mogelijkheden|termine?|terminvorschl(ä|ae)ge|zeiten|zeitfenster|availability|beschikbaarheid)\b/i,
  /\b(a few|some|several|een (aantal|paar)|enkele|einige|ein paar)\s+(time|times|moments|momenten|tijden|tijdstippen|options|opties|termine|dates|data|slots|zeiten)\b/i,
  /\bwhen (are|would|could|will) you (be )?(available|free)|\bwhat times? (would |could )?(work|suit|suits)|\bwanneer (ben|zou|komt|kan|heb|past|schikt)\s+(je|u|het)|\bwann (haben|h(ä|ae)tten|passt) (sie|es)/i
];
var YES_WORD = /\b(yes|yeah|ja|sure|graag|gladly|happy to|glad to|would like to|i'd like to|we'd like to|would love to|i would like|we would like|interested in|open to|gerne|gern|zeker|prima|sounds (good|great|interesting)|klinkt (goed|interessant|leuk)|let'?s|lijkt me (goed|leuk|interessant|een goed idee)|good idea|goed idee|willen (we )?graag|wil (ik )?graag|why not|waarom niet|of course|natuurlijk|absolutely|definitely)\b/i;
var CALL_WORD = /\b(call|chat|talk|meeting|meet|speak|gesprek|gesprekje|bellen|belafspraak|kennismaken|kennismaking|kennismakingsgesprek|afspraak|spreken|telefonat|telefonieren|gespr(ä|ae)ch|videocall|video call|teams|zoom|sprechen|kennenlernen)\b/i;
var SHORT_YES = /^\s*(yes|yes please|sure|ja|ja graag|graag|gerne|ja gerne|sounds good|klinkt goed|prima|okay|ok|absolutely|definitely|of course|zeker)\b/i;
var SCHEDULING_QUESTION = /\b(time|times|slot|slots|moment|momenten|tijd|tijden|tijdstip|available|availability|beschikbaar|schikt|uitkomt|uitkomen|past|passt|wann|wanneer|when|termin|termine|zeit|call|gesprek|meeting|options|opties|work for you|works for you|suit you|suits you|convenient)\b/i;

function questions_(text) {
  return (text.match(/[^.?!\n]*\?/g) || []).map(function (q) { return q.trim(); }).filter(Boolean);
}

// The sign-off and everything after it (name, phone, address, "Sent from Outlook") is not part of the answer.
// A whole line of sign-off words ("Met vriendelijke groet/ Kind regards,"), or a "Sent from" line. "Best time for
// us is Tuesday" is not a sign-off: the line must hold nothing but those words.
var SIGNOFF = /^[ \t]*(?:(?:kind regards|best regards|warm regards|regards|best|best wishes|thanks again|met vriendelijke groet(?:en)?|vriendelijke groet(?:en)?|hartelijke groet(?:en)?|groet(?:en|jes)?|mvg|mit freundlichen gr(?:ü|ue)(?:ß|ss)en|viele gr(?:ü|ue)(?:ß|ss)e|beste gr(?:ü|ue)(?:ß|ss)e|liebe gr(?:ü|ue)(?:ß|ss)e|cheers)[ \t,!.\/]*)+$|^[ \t]*(?:sent from my|verzonden (?:vanaf|vanuit|met)|von meinem)\b.*$/im;

function beforeSignoff(text) {
  var t = (text || '').trim();
  var m = SIGNOFF.exec(t);
  return m && m.index > 0 ? t.slice(0, m.index).trim() : t;
}

function sentences_(text) {
  return text.split(/\n+|(?:[.!?])\s+/).map(function (s) { return s.trim(); }).filter(Boolean);
}

function asksTimes_(s) { return ASK_TIMES.some(function (re) { return re.test(s); }); }

/**
 * yes | question | unsure for a human reply that is not a decline or opt-out.
 * yes only when the reply clearly agrees to a call or asks for times, with no condition attached:
 * no negation or "but", no day, date, month or time of its own, no question other than about scheduling,
 * not long. Everything else is for Manuel (unsure) or the /replies desk (question).
 */
function classifyIntent(text) {
  var t = beforeSignoff(text);
  if (!t) return { intent: 'unsure', why: 'empty reply' };
  var qs = questions_(t);
  var offTopic = qs.filter(function (q) { return !SCHEDULING_QUESTION.test(q); });
  if (offTopic.length) return { intent: 'question', why: 'asks: ' + offTopic[0].slice(0, 120) };
  var asks = asksTimes_(t);
  var rest = t.replace(MET_CONSTRAINT, ' ');
  var c = TIME_CONSTRAINT.exec(rest);
  var yes = asks || (YES_WORD.test(t) && CALL_WORD.test(t)) || (t.length <= 80 && SHORT_YES.test(t));
  if (!yes) {
    if (c && CALL_WORD.test(t)) return { intent: 'unsure', constraint: true, why: 'proposes or limits a time ("' + c[0] + '"): offer slots by hand' };
    return { intent: 'unsure', why: 'no clear yes to a call' };
  }
  if (t.length > 700) return { intent: 'unsure', why: 'long reply: read it yourself' };
  // When they plainly ask for times, a "but" elsewhere ("we already use AI, but we are open to...") is about
  // something else; only one in the sentence that asks for the call or the times counts. A plain yes is read whole.
  var scope = asks ? sentences_(t).filter(function (s) { return CALL_WORD.test(s) || asksTimes_(s); }).join(' ') : t;
  if (NEGATION.test(scope)) return { intent: 'unsure', why: 'a yes with a "not" or "but" in it' };
  if (c) return { intent: 'unsure', constraint: true, why: 'names a time constraint ("' + c[0] + '"): offer slots by hand' };
  return { intent: 'yes', why: asks ? 'asks for times' : 'says yes to a call' };
}

// ---------------------------------------------------------------- they picked a time

var WEEKDAY_WORDS = {
  mon: /\b(monday|mon|maandag|montag)\b/i, tue: /\b(tuesday|tue|tues|dinsdag|dienstag)\b/i,
  wed: /\b(wednesday|wed|woensdag|mittwoch)\b/i, thu: /\b(thursday|thu|thur|thurs|donderdag|donnerstag)\b/i,
  fri: /\b(friday|fri|vrijdag|freitag)\b/i
};
var MONTH_RE = /^(jan|feb|mar|maa|apr|may|mei|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)/i;
var MONTH_INDEX = { jan: 1, feb: 2, mar: 3, maa: 3, apr: 4, may: 5, mei: 5, mai: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, okt: 10, nov: 11, dec: 12, dez: 12 };
var ORDINALS = [
  [0, /\b(the |de |het |der |die |das )?(first|1st|eerste|erste)\s+(one|option|slot|time|moment|optie|voorstel|termin|tijd)\b|\b(option|optie|termin)\s*(1|one|een)\b|#1\b/i],
  [1, /\b(the |de |het |der |die |das )?(second|2nd|tweede|zweite)\s+(one|option|slot|time|moment|optie|voorstel|termin|tijd)\b|\b(option|optie|termin)\s*(2|two|twee)\b|#2\b/i],
  [2, /\b(the |de |het |der |die |das )?(third|3rd|derde|dritte)\s+(one|option|slot|time|moment|optie|voorstel|termin|tijd)\b|\b(option|optie|termin)\s*(3|three|drie)\b|#3\b/i]
];

/** Clock times named in the text, as "HH:MM". A bare number counts only after "at/om/um" or with am/pm/uur/h. */
function timesIn(text) {
  var out = [];
  var re = /(\b(?:at|om|um|around|rond|gegen|from|vanaf)\s+)?\b([01]?\d|2[0-3])(?:[:.]([0-5]\d))?(\s*(?:am|pm|a\.m\.|p\.m\.|uur|u|h|o'clock|uhr))?(?![\d\/-])/gi;
  var m;
  while ((m = re.exec(text)) !== null) {
    var after = text.slice(re.lastIndex).replace(/^\s+/, '');
    var before = text.slice(0, m.index).replace(/\s+$/, '');
    if (MONTH_RE.test(after) || /(option|optie|termin|#|nr\.?|no\.?)$/i.test(before) ||
        /^(min|minutes|minuten|people|mensen|personen|days|dagen|tage|weeks|weken)/i.test(after) ||
        (!m[1] && MONTH_RE.test((before.match(/[a-z]+$/i) || [''])[0]))) continue;  // "December 2", not "2 December at 10"
    if (!m[1] && m[3] === undefined && !m[4]) continue;
    var h = +m[2];
    var suffix = (m[4] || '').toLowerCase().replace(/\s|\./g, '');
    if (suffix === 'pm' && h < 12) h += 12;
    if (suffix !== 'am' && h >= 1 && h < 8) h += 12;  // "at 2" in office hours is 14:00
    out.push(pad2_(h) + ':' + (m[3] || '00'));
  }
  return out;
}

/** Days named as dates ("2 December", "2 dec", "2/12"), as "MM-DD". */
function datesIn(text) {
  var out = [];
  var m;
  var re1 = /\b(\d{1,2})(?:st|nd|rd|th|e)?\s+(?:of\s+)?([a-z]{3,})/gi;
  while ((m = re1.exec(text)) !== null) {
    var mi = MONTH_INDEX[m[2].slice(0, 3).toLowerCase()];
    if (mi && MONTH_RE.test(m[2])) out.push(pad2_(mi) + '-' + pad2_(+m[1]));
  }
  var re2 = /\b(\d{1,2})[\/-](\d{1,2})\b/g;
  while ((m = re2.exec(text)) !== null) {
    if (+m[2] >= 1 && +m[2] <= 12 && +m[1] >= 1 && +m[1] <= 31) out.push(pad2_(+m[2]) + '-' + pad2_(+m[1]));
  }
  return out;
}

/**
 * Which of the held slots (sorted naive starts) the reply names.
 * {slot} when exactly one fits; {ambiguous: [...]} when several do; {none: true} when the reply names a day or
 * time we do not hold; null when it names no day, date, time or option at all.
 */
function matchPick(text, held) {
  var t = text || '';
  var cands = (held || []).slice().sort();
  if (!cands.length) return null;
  var said = false;
  for (var i = 0; i < ORDINALS.length; i++) {
    if (ORDINALS[i][1].test(t)) {
      said = true;
      cands = cands[ORDINALS[i][0]] ? [cands[ORDINALS[i][0]]] : [];
      break;
    }
  }
  var days = Object.keys(WEEKDAY_WORDS).filter(function (d) { return WEEKDAY_WORDS[d].test(t); });
  if (days.length) { said = true; cands = cands.filter(function (s) { return days.indexOf(weekdayOf(s)) >= 0; }); }
  var dates = datesIn(t);
  if (dates.length) { said = true; cands = cands.filter(function (s) { return dates.indexOf(s.slice(5, 10)) >= 0; }); }
  var times = timesIn(t);
  if (times.length) { said = true; cands = cands.filter(function (s) { return times.indexOf(hmOf(s)) >= 0; }); }
  if (!said) return null;
  if (cands.length === 1) return { slot: cands[0] };
  if (cands.length > 1) return { ambiguous: cands };
  return { none: true };
}

// ---------------------------------------------------------------- they named a day ("free next Wednesday?")

var WD_IDX = { mon: 0, tue: 1, wed: 2, thu: 3, fri: 4, sat: 5, sun: 6 };
var WD_FULL = {
  mon: 'monday|maandag|montag', tue: 'tuesday|dinsdag|dienstag', wed: 'wednesday|woensdag|mittwoch',
  thu: 'thursday|donderdag|donnerstag', fri: 'friday|vrijdag|freitag', sat: 'saturday|zaterdag|samstag',
  sun: 'sunday|zondag|sonntag'
};
var DAY_MOD = '(next week|volgende week|n(?:ä|ae)chste woche|next|volgende|n(?:ä|ae)chsten|n(?:ä|ae)chste|this|deze|diesen|coming|komende|aanstaande|kommenden|kommende)';
var NEXT_WEEK = /\b(next week|volgende week|komende week|n(ä|ae)chste woche|in der n(ä|ae)chsten woche)\b/i;
var THIS_WEEK = /\b(this week|deze week|diese woche)\b/i;
var MORNING = /\b(morning|mornings|ochtend|'s ochtends|vormittag|vormittags)\b/i;
var AFTERNOON = /\b(afternoon|afternoons|middag|'s middags|nachmittag|nachmittags)\b/i;

function plusDays(day, n) { return dayOf(msToNaive(naiveToMs(day) + n * 86400000)); }
function mondayOf(day) { return plusDays(day, -WD_IDX[weekdayOf(day)]); }
function dayLabel(day) { return LONG_DAYS[weekdayOf(day)] + ' ' + (+day.slice(8, 10)) + ' ' + MONTHS[+day.slice(5, 7) - 1]; }

/**
 * The days a reply names, read from the day it was sent. null when it names no day or week.
 * {days: ['2026-12-02'], part: 'am'|'pm'|null, time: 'HH:MM'|null, label} or {unclear: why}.
 * "next Wednesday" sent on a Monday could be either week: unclear. Any other time word left over
 * ("after 3", "in January") makes it unclear too: those are for Manuel.
 */
function namedDays(text, sent) {
  var t = beforeSignoff(text);
  var sentDay = dayOf(sent);
  var sentIdx = WD_IDX[weekdayOf(sentDay)];
  var days = [], rest = t, label = '';
  for (var wd in WD_FULL) {
    var re = new RegExp('(?:\\b' + DAY_MOD + '\\s+)?\\b(' + WD_FULL[wd] + ')\\b', 'gi');
    var m;
    while ((m = re.exec(t)) !== null) {
      var mod = (m[1] || '').toLowerCase();
      var idx = WD_IDX[wd], d;
      if (/week|woche/.test(mod)) d = plusDays(mondayOf(sentDay), 7 + idx);
      else if (/^(next|volgende|n(ä|ae)chste)/.test(mod)) {
        if (idx > sentIdx) return { unclear: '"' + m[0] + '" could mean this week or next' };
        d = plusDays(mondayOf(sentDay), 7 + idx);
      } else if (/^(this|deze|diesen)/.test(mod)) {
        d = plusDays(mondayOf(sentDay), idx);
        if (d <= sentDay) return { unclear: '"' + m[0] + '" has already passed' };
      } else {
        d = plusDays(sentDay, ((idx - sentIdx + 6) % 7) + 1);  // the first one after the day they wrote
      }
      if (days.indexOf(d) < 0) days.push(d);
      rest = rest.replace(m[0], ' ');
    }
  }
  datesIn(t).forEach(function (md) {
    var d = sentDay.slice(0, 4) + '-' + md;
    if (d < sentDay) d = (+sentDay.slice(0, 4) + 1) + '-' + md;
    if (days.indexOf(d) < 0) days.push(d);
  });
  rest = rest.replace(/\b\d{1,2}(st|nd|rd|th|e)?\s+(of\s+)?(jan|feb|mar|maa|apr|may|mei|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-z]*\b|\b\d{1,2}[\/-]\d{1,2}\b/gi, ' ');
  if (!days.length && NEXT_WEEK.test(t)) {
    for (var i = 0; i < 5; i++) days.push(plusDays(mondayOf(sentDay), 7 + i));
    label = 'next week';
  } else if (!days.length && THIS_WEEK.test(t)) {
    for (var j = sentIdx + 1; j < 5; j++) days.push(plusDays(mondayOf(sentDay), j));
    label = 'later this week';
  }
  if (!days.length) return null;
  rest = rest.replace(NEXT_WEEK, ' ').replace(THIS_WEEK, ' ');
  var part = MORNING.test(t) && !AFTERNOON.test(t) ? 'am' : AFTERNOON.test(t) && !MORNING.test(t) ? 'pm' : null;
  rest = rest.replace(MORNING, ' ').replace(AFTERNOON, ' ').replace(MET_CONSTRAINT, ' ');
  var times = timesIn(t);
  if (times.length > 1) return { unclear: 'names several times' };
  rest = rest.replace(/(\b(at|om|um|around|rond|gegen)\s+)?\b([01]?\d|2[0-3])([:.][0-5]\d)?\s*(am|pm|a\.m\.|p\.m\.|uur|u|h|o'clock|uhr)?\b/gi, ' ');
  var left = TIME_CONSTRAINT.exec(rest);
  if (left) return { unclear: 'also says "' + left[0] + '"' };
  if (times.length && days.length > 1) return { unclear: 'a time on more than one day' };
  days.sort();
  return { days: days, part: part, time: times[0] || null, label: label || days.map(dayLabel).join(' or ') };
}

/** Whether a slot they proposed themselves fits every rule: day, hours, tutorials, 4 working hours, last day, free. */
function slotAllowed(slot, now, events, rules) {
  var e = addMinutes(slot, rules.minutes);
  var wd = weekdayOf(slot);
  if ((rules.days || []).indexOf(wd) < 0) return 'not a call day';
  if (hmOf(slot) < rules.start || dayOf(e) !== dayOf(slot) || hmOf(e) > rules.end) return 'outside call hours';
  if ((rules.avoid || []).some(function (w) { return w.day === wd && hmOf(slot) < w.to && w.from < hmOf(e); })) return 'a tutorial';
  if (slot < workingHoursFrom(now, rules, rules.min_working_hours || 0)) return 'too soon';
  if (rules.last_day && dayOf(slot) > rules.last_day) return 'after the last call day';
  if (!isFree(slot, rules.minutes, busyWindows(events), rules.buffer_minutes)) return 'busy';
  return null;
}

// ---------------------------------------------------------------- names and text

var FREE_MAIL = /^(gmail|googlemail|hotmail|outlook|live|msn|yahoo|icloud|me|kpnmail|kpnplanet|ziggo|xs4all|planet|hetnet|home|casema|chello|zonnet|gmx|web|t-online|freenet|proton|protonmail)\./i;
var ORG_WORDS = /\b(stichting|foundation|vereniging|association|team|info|office|secretariaat|secretariat|administratie|gemeente|bestuur|board|contact|redactie|support|helpdesk|e\.?v\.?|gmbh|b\.?v\.?|ngo|org|centrum|center|centre|fonds|netwerk|network)\b/i;
var ROLE_LOCAL = /^(info|contact|office|secretariaat|secretaris|admin|administratie|mail|post|hello|hallo|team|bestuur|board|support|vrijwilligers|vrijwilligerswerk|communicatie|redactie|kantoor|algemeen)\b/i;

function addressOf(fromHeader) {
  var m = /[\w.+'-]+@[\w-]+(\.[\w-]+)+/.exec(fromHeader || '');
  return m ? m[0].toLowerCase() : '';
}

/** A greeting name only when the From header plainly carries a person's first name; else '' (we write "Hello,"). */
function firstName(fromHeader) {
  var addr = addressOf(fromHeader);
  var name = (fromHeader || '').replace(/<[^>]*>/g, '').replace(/"/g, '').trim();
  if (!name || name.indexOf('@') >= 0 || ORG_WORDS.test(name)) return '';
  if (name.indexOf(',') >= 0) name = name.split(',')[1].trim();       // "Jansen, Elin"
  var parts = name.split(/\s+/);
  // A shared inbox (info@, secretaris@) with a one-word name may be anyone; a full name there is the person writing.
  if (parts.length < 2 && ROLE_LOCAL.test(addr.split('@')[0])) return '';
  if (parts.length > 4) return '';
  var first = parts[0];
  if (first.length < 2 || /\./.test(first) || !/^[A-Za-zÀ-ÿ'-]+$/.test(first) || first === first.toUpperCase()) return '';
  return first.charAt(0).toUpperCase() + first.slice(1).toLowerCase();
}

/** Short label for the ping and the hold title: the sender's domain, or their name on a shared mail provider. */
function orgLabel(fromHeader) {
  var addr = addressOf(fromHeader);
  var dom = addr.split('@')[1] || '';
  if (dom && !FREE_MAIL.test(dom)) return dom;
  var name = (fromHeader || '').replace(/<[^>]*>/g, '').replace(/"/g, '').trim();
  return name || addr || 'unknown sender';
}

function greet_(template, first) {
  return first ? template.replace(/\{first_name\}/g, first) : template.replace(/Hi \{first_name\},/g, 'Hello,');
}

/** The offer reply: template with {first_name} and {slots} (one "- Tuesday 1 December at 10:00" line each). */
function renderOffer(template, first, slots) {
  var lines = slots.map(function (s) { return '- ' + formatSlotLong(s); }).join('\n');
  return greet_(template, first).replace(/\{slots\}/g, lines).trim() + '\n';
}

/** The offer when they named a day: template with {first_name}, {day} and {slots}. */
function renderOfferDay(template, first, day, slots) {
  return renderOffer(template.replace(/\{day\}/g, day), first, slots);
}

/** Manuel's own times (reply-to-send "Thu 14:00"): the offer template for two or more, one plain line for one. */
function renderOwnTimes(offerTemplate, first, slots) {
  if (slots.length > 1) return renderOffer(offerTemplate, first, slots);
  return (first ? 'Hi ' + first + ',' : 'Hello,') + '\n\nThank you. Would ' + formatSlotLong(slots[0]) +
    ' work for you? Once you confirm, I will send you a calendar invite with a Google Meet link.\n\nKind regards,\nManuel\n';
}

/** The confirmation after a pick: template with {first_name} and {slot}. */
function renderConfirm(template, first, slot) {
  return greet_(template, first).replace(/\{slot\}/g, formatSlotLong(slot)).trim() + '\n';
}

function signature(sender) {
  return '--\n' + sender.name + ', ' + sender.role + '\n' + sender.organisation + '\n';
}

// ---------------------------------------------------------------- holds

/**
 * The holds to release now: an offered hold `holdHours` after it was made (heldAt, an ISO instant), any hold
 * once its slot has started. A picked hold stays until the invite is sent (replies.py invite releases it).
 * holds: [{slot, state, heldAt}], now: naive wall clock, nowMs: the same instant in ms.
 */
function lapsedHolds(holds, now, nowMs, holdHours) {
  var limit = nowMs - holdHours * 3600000;
  return (holds || []).filter(function (h) {
    return !h.slot || h.slot <= now || (h.state === 'offered' && h.heldAt && new Date(h.heldAt).getTime() < limit);
  });
}

// ---------------------------------------------------------------- one thread, one decision

/**
 * The decision for one outreach thread. Pure: Main.js gathers the facts and carries the decision out.
 * input: {messages: [{id, from, subject, body, headers, mine, draft}] oldest first, lang,
 *         holds: [{slot, state}] (this thread's holds), now, events (both calendars + every hold), rules}
 * returns {action, why, message?, text?, slots?, slot?}
 *   skip            nothing to do (answered, auto mail, a draft already waits)
 *   release         a bounce, opt-out or decline: no answer ever, drop this thread's holds
 *   offer           draft the offer with `slots`, hold them
 *   confirm         draft the confirmation of `slot`, mark that hold picked (invite prepared)
 *   needs_you       no draft; ping Manuel to answer through /replies
 */
function decideThread(input) {
  var msgs = (input.messages || []).filter(function (m) { return !m.draft; });
  var hasDraft = (input.messages || []).some(function (m) { return m.draft; });
  var target = null, text = '';
  for (var i = msgs.length - 1; i >= 0; i--) {
    var m = msgs[i];
    if (m.mine) return { action: 'skip', why: 'answered: our message is the newest' };
    var kind = classifyMessage(m);
    if (kind === 'auto') continue;
    text = stripQuote(m.body || '');
    if (kind === 'bounce' || kind === 'opt_out') return { action: 'release', why: kind, message: m };
    if (isDecline(text)) return { action: 'release', why: 'decline', message: m };
    target = m;
    break;
  }
  if (!target) return { action: 'skip', why: 'no human reply' };
  if (hasDraft) return { action: 'skip', why: 'a draft already waits in this thread', message: target };
  if (input.lang && input.lang !== 'en') {
    return { action: 'needs_you', why: 'German thread: there is no German reply template', message: target, text: text };
  }
  var offered = (input.holds || []).filter(function (h) { return h.state === 'offered'; })
    .map(function (h) { return h.slot; }).sort();
  if ((input.holds || []).some(function (h) { return h.state === 'picked'; })) {
    return { action: 'needs_you', why: 'they wrote again after picking a time', message: target, text: text };
  }
  if (offered.length) {
    var said = beforeSignoff(text);
    var p = matchPick(said, offered);
    var offTopic = questions_(said).filter(function (q) { return !SCHEDULING_QUESTION.test(q); });
    if (p && p.slot && !NEGATION.test(said) && !offTopic.length && said.length <= 500) {
      return { action: 'confirm', why: 'picked ' + formatSlotShort(p.slot), message: target, text: text, slot: p.slot };
    }
    var why = !p ? 'answered our times without naming one'
      : p.ambiguous ? 'could mean ' + p.ambiguous.map(formatSlotShort).join(' or ')
      : p.none ? 'names a time we did not offer'
      : 'picked a time but adds a condition or question';
    return { action: 'needs_you', why: why, message: target, text: text };
  }
  var c = classifyIntent(text);
  if (c.constraint) {
    // They named a day ("free for a call next Wednesday?"): offer that day, or confirm the exact time they proposed.
    var nd = namedDays(text, target.date || input.now);
    if (!nd) return { action: 'needs_you', why: c.why, message: target, text: text };
    if (nd.unclear) return { action: 'needs_you', why: nd.unclear, message: target, text: text };
    if (nd.time) {
      var proposed = nd.days[0] + 'T' + nd.time;
      var no = slotAllowed(proposed, input.now, input.events || [], input.rules);
      if (no) return { action: 'needs_you', why: 'they proposed ' + formatSlotShort(proposed) + ', which is ' + no, message: target, text: text };
      return { action: 'confirm', proposed: true, why: 'proposed ' + formatSlotShort(proposed) + ', which is free', message: target, text: text, slot: proposed };
    }
    var daySlots = earliestSlots(input.now, input.events || [], input.rules, input.rules.offer_slots || 3, { days: nd.days, part: nd.part });
    if (daySlots.length < 2) {
      return { action: 'needs_you', why: (daySlots.length ? 'only one free slot' : 'no free slot') + ' on ' + nd.label +
        (daySlots.length ? ' (' + formatSlotShort(daySlots[0]) + ')' : ''), message: target, text: text };
    }
    return { action: 'offer', day: nd.label, why: 'named ' + nd.label, message: target, text: text, slots: daySlots };
  }
  if (c.intent !== 'yes') return { action: 'needs_you', why: c.why, message: target, text: text };
  var slots = earliestSlots(input.now, input.events || [], input.rules, input.rules.offer_slots || 3);
  if (slots.length < 2) {
    return { action: 'needs_you', why: 'a yes, but fewer than 2 free slots before ' + input.rules.last_day, message: target, text: text };
  }
  return { action: 'offer', why: c.why, message: target, text: text, slots: slots };
}

// ---------------------------------------------------------------- Manuel's answer to a ping (reply-to-send)

// Manuel 2026-11-26: answering the desk's mail from his personal Gmail sends the draft ("send") or replaces the
// times ("Thu 14:00"). Only the text above the quoted ping counts.
var CMD_SEND = /^\s*(send|send it|yes|ok|okay|go|go ahead|book|book it|sure|ja|y)\b/i;
var CMD_CANCEL = /^\s*(cancel|stop|don'?t|do not|no|hold|wait|niet)\b/i;
var CMD_DAYS = { mon: 'mon', monday: 'mon', tue: 'tue', tues: 'tue', tuesday: 'tue', wed: 'wed', wednesday: 'wed',
  thu: 'thu', thur: 'thu', thurs: 'thu', thursday: 'thu', fri: 'fri', friday: 'fri', sat: 'sat', saturday: 'sat',
  sun: 'sun', sunday: 'sun', ma: 'mon', di: 'tue', wo: 'wed', do: 'thu', vr: 'fri', maandag: 'mon', dinsdag: 'tue',
  woensdag: 'wed', donderdag: 'thu', vrijdag: 'fri' };
var CMD_MONTHS = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, mei: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, okt: 10, nov: 11, dec: 12 };

/** The times in Manuel's answer, as naive slots, or {error}. "Thu 14:00", "3 Dec 10:00 or Fri 15:30", "tomorrow 9am".
 * A time without a day takes the day named before it; a day is the next one from now (today if the time is later). */
function commandSlots(text, now) {
  var parts = (text || '').split(/,|;|\n|\bor\b|\band\b|\bof\b|\ben\b/i);
  var out = [], day = null, today = dayOf(now);
  for (var i = 0; i < parts.length; i++) {
    var p = parts[i].toLowerCase();
    var tm = /\b(\d{1,2})(?:[:.](\d{2}))\s*(am|pm)?|\b(\d{1,2})\s*(am|pm|h|uur)\b/.exec(p);
    var dm = /\b(\d{1,2})\s*(jan|feb|mar|apr|may|mei|jun|jul|aug|sep|oct|okt|nov|dec)[a-z]*\b/.exec(p);
    var wm = /\b(today|vandaag|tomorrow|morgen|mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?|maandag|dinsdag|woensdag|donderdag|vrijdag|ma|di|wo|do|vr)\b/.exec(p);
    var hm = null;
    if (tm) {
      var h = +(tm[1] || tm[4]), m = tm[2] ? +tm[2] : 0, ap = tm[3] || tm[5];
      if (ap === 'pm' && h < 12) h += 12;
      if (ap === 'am' && h === 12) h = 0;
      if (h > 23 || m > 59) return { error: 'cannot read the time in "' + parts[i].trim() + '"' };
      hm = pad2_(h) + ':' + pad2_(m);
    }
    if (dm) {
      var y = +today.slice(0, 4), d0 = y + '-' + pad2_(CMD_MONTHS[dm[2]]) + '-' + pad2_(+dm[1]);
      if (d0 < today) d0 = (y + 1) + d0.slice(4);
      day = d0;
    } else if (wm) {
      var w = wm[1];
      if (w === 'today' || w === 'vandaag') day = today;
      else if (w === 'tomorrow' || w === 'morgen') day = plusDays(today, 1);
      else {
        var want = CMD_DAYS[w] || CMD_DAYS[w.slice(0, 3)];
        var ahead = (WD_IDX[want] - WD_IDX[weekdayOf(today)] + 7) % 7;
        day = plusDays(today, ahead);
        if (ahead === 0 && hm && today + 'T' + hm <= now) day = plusDays(today, 7);
      }
    }
    if (!hm) continue;
    if (!day) return { error: 'which day for ' + hm + '? Write it like "Thu 14:00" or "3 Dec 14:00"' };
    var slot = day + 'T' + hm;
    if (slot <= now) return { error: formatSlotShort(slot) + ' is in the past' };
    if (out.indexOf(slot) < 0) out.push(slot);
  }
  return out;
}

/**
 * What Manuel's answer asks for. text: his message with the quoted ping removed.
 * {action: 'times', slots} | {action: 'send'} | {action: 'cancel'} | {action: 'unclear', why}
 * Times win over "send": "ok, but make it Thu 14:00" sends Thu 14:00.
 */
function parseCommand(text, now) {
  var t = beforeSignoff(stripQuote(text || '')).trim();
  if (!t) return { action: 'unclear', why: 'empty answer' };
  var s = commandSlots(t, now);
  if (s.error) return { action: 'unclear', why: s.error };
  if (s.length) return { action: 'times', slots: s };
  if (CMD_CANCEL.test(t)) return { action: 'cancel' };
  if (CMD_SEND.test(t)) return { action: 'send' };
  return { action: 'unclear', why: 'answer "send", a time like "Thu 14:00", or "cancel"' };
}

/** Is this answer really Manuel's? From his address, Gmail's own DKIM/DMARC check passed, and the code of the ping
 * he answers is known and fresh. Returns '' when it may act, else the reason it may not. */
function commandRefusal(c) {
  if ((c.from || '').toLowerCase() !== (c.pingTo || '').toLowerCase()) return 'not from ' + c.pingTo;
  var auth = (c.auth || '').toLowerCase();
  if (auth.indexOf('dmarc=pass') < 0 && !/dkim=pass[^;]*header\.(i|d)=@?gmail\.com/.test(auth)) {
    return 'Gmail could not confirm it came from your account (no DKIM/DMARC pass)';
  }
  if (!c.token) return 'no open request with that code (already used, or older than ' + c.maxHours + ' h)';
  if (c.ageHours > c.maxHours) return 'the request is older than ' + c.maxHours + ' h: answer the newest mail';
  return '';
}

// What Manuel should do with a reply the desk left to him, in plain words (the ping and the evening mail).
function nextStep(why) {
  var w = why || '';
  if (/^no clear yes/.test(w)) return 'Read it. If it is a no: nothing to do, it gets no answer and no follow-up. If it is a maybe or a question: /replies on the PC drafts an answer.';
  if (/^asks: /.test(w)) return 'They asked something. /replies on the PC drafts the answer with the call ask.';
  if (/^German thread/.test(w)) return '/replies on the PC drafts it in German.';
  if (/^long reply/.test(w)) return 'Long message: read it yourself, then /replies on the PC.';
  if (/time|picked|proposed|free slot|slots/.test(w)) return 'They want a time the desk cannot match on its own. Reply with a time yourself, or /replies on the PC.';
  return 'Open the thread and decide, or /replies on the PC.';
}

// ---------------------------------------------------------------- the reminder when an offer goes unanswered (Manuel 2026-11-27)

// Our offer of times ends with one of these lines (templates offer/offer_day, renderOwnTimes). The reminder does not.
var OFFER_LINE = /Once you pick one, I will send|Once you confirm, I will send/;

/** Working days strictly between the day of `fromNaive` and the day of `toNaive` (both excluded). */
function workdaysBetween(fromNaive, toNaive, days) {
  var n = 0, d = nextDay(dayOf(fromNaive)), end = dayOf(toNaive);
  days = days || CORE_DAYS.slice(0, 5);
  for (var i = 0; d < end && i < 60; i++, d = nextDay(d)) if (days.indexOf(weekdayOf(d)) >= 0) n++;
  return n;
}

/**
 * Is one reminder due in this thread? Pure. input: {messages: real messages oldest first [{mine, date, body}],
 * now, rules, after (working days), nudged (already reminded once)}. Returns '' when due, else why not.
 * Due when: our offer of times is the newest message, they wrote before it, `after` full working days passed,
 * no reminder yet, and now is a working day between 09:00 and 17:00, before the last call day.
 */
function nudgeRefusal(input) {
  var msgs = input.messages || [], rules = input.rules || {}, now = input.now;
  var last = msgs[msgs.length - 1];
  if (!last || !last.mine) return 'our message is not the newest';
  if (!OFFER_LINE.test(stripQuote(last.body || ''))) return 'our newest message is not an offer of times';
  if (!msgs.some(function (m) { return !m.mine; })) return 'they never wrote';
  if (input.nudged) return 'already reminded once';
  if ((rules.days || CORE_DAYS.slice(0, 5)).indexOf(weekdayOf(now)) < 0) return 'not a working day';
  if (hmOf(now) < '09:00' || hmOf(now) >= '17:00') return 'outside 09:00-17:00';
  if (rules.last_day && dayOf(now) >= rules.last_day) return 'past the last call day';
  var w = workdaysBetween(last.date, now, rules.days);
  if (w < (input.after || 2)) return 'only ' + w + ' full working day(s) since the offer';
  return '';
}

/** The one reminder: the booking page, or a day and time of their own. */
function renderNudge(first, link) {
  return (first ? 'Hi ' + first + ',' : 'Hello,') + '\n\nJust following up on the times I sent. If none of them suits you, ' +
    'you can pick any time that works for you here: ' + link + '\n\nOr simply reply with a day and time, and I will ' +
    'send the invite.\n\nKind regards,\nManuel\n';
}

// ---------------------------------------------------------------- the evening mail

// The title tools/replies.py invite gives a booked call ("<org> x 180 Degrees Consulting: 30-minute call").
var CALL_TITLE = / x 180 Degrees Consulting: \d+-minute call$/;

/**
 * The 19:30 mail to Manuel (Main.js evening()). Pure.
 * input: {decisions: [{action, why, label}] from a dry pass over every outreach thread (seen ones too),
 *         holds: [{org, slot, state}], events: both calendars from this Monday on, now, rules}
 * returns {subject, body}, or null on a day that is not a call day (no mail at the weekend).
 */
function eveningDigest(input) {
  var now = input.now, rules = input.rules || {};
  if ((rules.days || CORE_DAYS.slice(0, 5)).indexOf(weekdayOf(now)) < 0) return null;
  var today = dayOf(now), monday = mondayOf(today), tomorrow = plusDays(today, 1);
  var dec = input.decisions || [];
  var waiting = dec.filter(function (d) { return d.action === 'needs_you'; });
  var drafts = dec.filter(function (d) {
    return d.action === 'offer' || d.action === 'confirm' || (d.action === 'skip' && /^a draft already waits/.test(d.why || ''));
  });
  var open = (input.holds || []).filter(function (h) { return h.slot && h.slot > now; });
  var calls = (input.events || []).filter(function (e) { return e.start && !e.cancelled && CALL_TITLE.test(e.title || ''); });
  var week = calls.filter(function (e) { return dayOf(e.start) >= monday && dayOf(e.start) < plusDays(monday, 7); });
  var tmr = calls.filter(function (e) { return dayOf(e.start) === tomorrow; })
    .sort(function (a, b) { return a.start < b.start ? -1 : 1; });
  var byOrg = {};
  open.forEach(function (h) { (byOrg[h.org] = byOrg[h.org] || []).push(h); });
  var holdLines = Object.keys(byOrg).sort().map(function (org) {
    return '  ' + org + ': ' + byOrg[org].sort(function (a, b) { return a.slot < b.slot ? -1 : 1; }).map(function (h) {
      return formatSlotShort(h.slot) + (h.state === 'picked' ? ' (picked, invite not sent)' : '');
    }).join(', ');
  });
  var lines = [
    'Replies only you can answer: ' + waiting.length,
    waiting.map(function (d, i) {
      var said = (d.text || '').replace(/\s+/g, ' ').trim();
      return '  ' + (i + 1) + '. ' + (d.from ? d.from + ' (' + d.label + ')' : d.label) +
        (said ? '\n     They wrote: "' + said.slice(0, 240) + (said.length > 240 ? '...' : '') + '"' : '') +
        '\n     Not automatic because: ' + d.why +
        '\n     What to do: ' + nextStep(d.why) + (d.link ? '\n     ' + d.link : '');
    }).join('\n\n'),
    'Sent by itself since the last evening mail: ' + (input.auto || []).length,
    (input.auto || []).map(function (a) { return '  ' + a; }).join('\n'),
    'Drafts waiting for you: ' + drafts.length,
    drafts.map(function (d) { return '  ' + d.label + (d.action === 'skip' ? '' : ' (' + d.action + ', drafted on the next 10-minute run)'); }).join('\n'),
    'Holds open: ' + open.length,
    holdLines.join('\n'),
    'Calls booked this week: ' + week.length,
    'Tomorrow (' + dayLabel(tomorrow) + '): ' + (tmr.length ? '' : 'no calls'),
    tmr.map(function (e) { return '  ' + hmOf(e.start) + ' ' + e.title; }).join('\n')
  ].filter(function (l) { return l !== ''; });
  var subject = 'evening: ' + waiting.length + ' for you to answer, ' + (input.auto || []).length + ' sent by itself, ' + drafts.length + ' drafts, ' + open.length + ' holds, ' +
    (tmr.length ? tmr.length + ' call' + (tmr.length > 1 ? 's' : '') + ' tomorrow' : 'no call tomorrow');
  return { subject: subject, body: lines.join('\n') + '\n\nIn chat: /replies.' };
}

if (typeof module !== 'undefined') {
  module.exports = {
    eveningDigest: eveningDigest, nextStep: nextStep, parseCommand: parseCommand, commandSlots: commandSlots,
    commandRefusal: commandRefusal, renderOwnTimes: renderOwnTimes,
    naiveToMs: naiveToMs, msToNaive: msToNaive, addMinutes: addMinutes, weekdayOf: weekdayOf,
    candidateSlots: candidateSlots, workingHoursFrom: workingHoursFrom, busyWindows: busyWindows,
    earliestSlots: earliestSlots, stripQuote: stripQuote, classifyMessage: classifyMessage, isDecline: isDecline,
    classifyIntent: classifyIntent, timesIn: timesIn, datesIn: datesIn, matchPick: matchPick,
    firstName: firstName, orgLabel: orgLabel, addressOf: addressOf, renderOffer: renderOffer,
    renderConfirm: renderConfirm, signature: signature, formatSlotLong: formatSlotLong,
    formatSlotShort: formatSlotShort, decideThread: decideThread, lapsedHolds: lapsedHolds,
    namedDays: namedDays, slotAllowed: slotAllowed, renderOfferDay: renderOfferDay,
    workdaysBetween: workdaysBetween, nudgeRefusal: nudgeRefusal, renderNudge: renderNudge
  };
}
