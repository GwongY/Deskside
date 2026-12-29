/* ---------------------------------------------------------------- speak in the chat
   The microphone button writes what was said into the message box, where it can still be changed. A call goes back and forth:
   what was said is sent at once, the answer is read out loud, then it listens again (secretary/voice/in_chat.py). The
   microphone belongs to the app, never to this page, and is closed while the AI thinks or speaks. */
var Talk = {mode: '', cards: [], step: null};
var micBtn = $('chat-mic'), callBtn = $('chat-call'), talkBar = $('talk-bar'), talkSays = $('talk-says');
var talkCut = $('talk-cut'), talkEnd = $('talk-end');
var TALK_STATES = {listening: 'Listening\u2026', hearing: 'Hearing you\u2026', writing: 'Writing it down\u2026', thinking: 'Working on it\u2026', speaking: 'Speaking\u2026'};
function talkOrder(kind) { voiceSay({talk: kind}); }
function talkDraw(state) {
  var on = !!Talk.mode, call = Talk.mode === 'call';
  talkBar.hidden = !on;
  micBtn.setAttribute('aria-pressed', String(Talk.mode === 'once')); callBtn.setAttribute('aria-pressed', String(call));
  callBtn.disabled = Talk.mode === 'once'; micBtn.disabled = call;
  if (!on) return;
  talkBar.dataset.state = state;
  talkSays.textContent = TALK_STATES[state] || 'Starting\u2026';
  talkCut.hidden = !(state === 'speaking' || state === 'listening' || state === 'hearing') || (call && state === 'listening');
  talkCut.textContent = state === 'speaking' ? 'Skip' : 'Done';
  talkEnd.textContent = call ? 'End call' : 'Cancel';
}
function talkNote(text, settings) {
  var n = add(el('div', 'msg-bot notice-note seq', text));
  if (settings) { var b = btn('Open Settings'); b.onclick = function () { location.hash = '#settings'; route(); }; n.appendChild(b); }
}
function talkStart(mode) {
  if (Talk.mode) return;
  if (mode === 'call' && location.hash !== '#ask') { location.hash = '#ask'; route(); }
  Talk.mode = mode; Talk.step = null; talkDraw('');
  getJSON('/api/voice').then(function (v) {
    if (!Talk.mode) return;
    if (!v.installed || !v.enabled || !voiceSocket) {
      Talk.mode = ''; talkDraw('');
      if (S.view !== 'ask') { location.hash = '#ask'; route(); }
      talkNote(!v.installed ? 'The listening part is not on this PC yet. Get it in Settings, AI, Talking and using apps.'
        : !v.enabled ? 'Press \u201cTurn on talking\u201d in Settings, AI first.' : 'The app is still starting. Try again in a moment.', !v.installed || !v.enabled);
      return;
    }
    talkOrder(mode);
  }).catch(function () { Talk.mode = ''; talkDraw(''); });
}
/* How an answer in the chat went, for the voice: the words, whether they are private, and the one step that may be answered with yes. */
function talkAnswer(ended, heard) {
  var out = {talk: 'answer', outcome: ended.outcome, reply: ended.reply || '', heard: heard, private: !!ended.private, step: ''};
  var cards = ended.cards || [];
  Talk.step = null;
  if (cards.length) {
    var d = cards[cards.length - 1], text = cards.length === 1 ? voiceText(d) : '';
    if (text) { Talk.step = d; out.outcome = 'approval'; out.reply = text; out.step = String(d.token_id); d.told = function (r) { talkTold(d, r, heard); }; }
    else out.outcome = 'look';
  }
  voiceSay(out);
}
function talkTold(d, r, heard) {  // the card was pressed, by hand or by a spoken yes
  if (Talk.mode !== 'call') return;
  talkAnswer({outcome: r.outcome, reply: r.reply, cards: r.card ? [r.card] : []}, heard);
}
function talkAsk(text) {
  if (S.chatBusy || voiceJob) { setTimeout(function () { if (Talk.mode === 'call') talkAsk(text); }, 300); return; }
  ask(text).then(function (ended) { if (Talk.mode === 'call') talkAnswer(ended || {outcome: 'failed'}, text); });
}
function talkGot(d) {
  if (d.type === 'talk_state') { if (Talk.mode) talkDraw(d.text); }
  else if (d.type === 'talk_text') {
    var had = input.value.replace(/\s+$/, '');
    input.value = (had ? had + ' ' : '') + d.text; input.focus({preventScroll: true});
    input.setSelectionRange(input.value.length, input.value.length);
  } else if (d.type === 'talk_ask') talkAsk(d.text);
  else if (d.type === 'talk_yes' || d.type === 'talk_no') {
    var step = Talk.step; Talk.step = null;
    // only the step that was shown, unchanged; otherwise nothing happens
    if (step && d.text === String(step.token_id) && step.press && step.press(d.type === 'talk_yes')) return;
    if (d.type === 'talk_yes') voiceSay({talk: 'answer', outcome: 'failed', reply: '', heard: ''});
  } else if (d.type === 'talk_end') {
    Talk.mode = ''; Talk.step = null; talkDraw('');
    if (d.text) talkNote(d.text);
  }
}
function talkGone() { if (Talk.mode) { Talk.mode = ''; Talk.step = null; talkDraw(''); } }  // the line to the app broke
micBtn.onclick = function () { if (Talk.mode === 'once') talkOrder('done'); else talkStart('once'); };
callBtn.onclick = function () { if (Talk.mode === 'call') talkOrder('end'); else talkStart('call'); };
talkCut.onclick = function () { talkOrder(talkCut.textContent === 'Skip' ? 'hush' : 'done'); };
talkEnd.onclick = function () { talkOrder('end'); };
form.addEventListener('submit', function () { if (Talk.mode === 'once') talkOrder('end'); });
function loadTalkButtons() {
  getJSON('/api/voice').then(function (v) { micBtn.hidden = callBtn.hidden = !v.supported; }).catch(function () {});
}
