// Feed real threads (JSON on stdin, from tools/cloud_dryrun.py) through the cloud desk's rules and print what it
// would do. Read-only: no Google call here. Holds and calendar events come in the JSON (empty when not readable).
const C = require('../Core.js');
const CFG = require('../Config.js');

let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => { raw += d; });
process.stdin.on('end', () => {
  const input = JSON.parse(raw);
  const events = input.events.slice();
  const out = [];
  for (const th of input.threads) {
    const holds = (input.holds || []).filter((h) => h.thread === th.id);
    const d = C.decideThread({ messages: th.messages, lang: th.lang, holds: holds, now: input.now, events: events, rules: CFG.rules });
    const their = d.message ? th.messages.find((m) => m.id === d.message.id) : null;
    const first = their ? C.firstName(their.from) : '';
    const row = { thread: th.id, org: their ? C.orgLabel(their.from) : '', action: d.action, why: d.why,
      text: (d.text || '').replace(/\s+/g, ' ').slice(0, 220) };
    if (d.action === 'offer') {
      row.slots = d.slots.map(C.formatSlotShort);
      row.draft = d.day ? C.renderOfferDay(CFG.templates.offer_day, first, d.day, d.slots)
        : C.renderOffer(CFG.templates.offer, first, d.slots);
      d.slots.forEach((s) => events.push({ title: 'Hold', start: s, end: C.addMinutes(s, CFG.rules.minutes) }));
    } else if (d.action === 'confirm') {
      row.slot = C.formatSlotShort(d.slot);
      row.slots = [row.slot + (d.proposed ? ' (their time, invite ready)' : ' (picked, invite ready)')];
      row.draft = C.renderConfirm(CFG.templates.confirm, first, d.slot);
      events.push({ title: 'Hold', start: d.slot, end: C.addMinutes(d.slot, CFG.rules.minutes) });
    }
    out.push(row);
  }
  process.stdout.write(JSON.stringify(out, null, 1));
});
