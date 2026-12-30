/* ---------------------------------------------------------------- UI language (English / 繁體中文（香港）) */
var uiLang = storeGet('cs.lang') === 'zh-HK' ? 'zh-HK' : 'en';

var ZH_UI = {
  /* Sidebar & status */
  'Home': '主頁',
  'Ask': '發問',
  'Schedule': '日程',
  'Vault': '保險庫',
  'Friends': '朋友',
  'Settings': '設定',
  'On this PC': '僅限本機',
  'Simulated data': '模擬資料',
  'Offline': '離線模式',
  'Lock': '鎖定',

  /* Home & Scam Check */
  'Check for new updates': '立即檢查更新',
  'Is this a scam?': '係咪詐騙？',
  'Works for SMS, WhatsApp, email, or a screenshot (paste or choose an image). Stays on this PC only and is not saved.': '適用於 SMS、WhatsApp、電郵或截圖（直接貼上或揀選圖片）。全程留喺本機處理，唔會儲存。',
  'Paste the message here — or press Ctrl+V with a screenshot': '貼上可疑訊息——或者直接按 Ctrl+V 貼上截圖',
  'Check message': '檢查訊息',
  'Check screenshot': '檢查截圖',
  'Clear': '清除',
  'Paste a message or screenshot first.': '請先貼上訊息或截圖。',
  'Checking on this PC...': '正在本機檢查⋯',
  'Reading screenshot on this PC...': '正在本機讀取截圖⋯',
  'Screenshot must be under 10 MB.': '截圖檔案必須小於 10 MB。',
  'Use a PNG, JPEG, WEBP, or BMP screenshot.': '請使用 PNG、JPEG、WEBP 或 BMP 格式截圖。',
  'Could not check that screenshot.': '無法檢查呢張截圖。',
  'Could not check that message.': '無法檢查呢條訊息。',
  'Next deadline': '下一個截止日期',
  'Nothing due soon': '短期內未有截止項目',
  'Set up': '開始設定',
  'Today': '今日',
  'Coming up': '即將到來',
  'See the whole week': '睇成個星期',
  'Nothing for today.': '今日暫時冇項目。',
  'Nothing scheduled today.': '今日未有安排。',
  'Nothing coming up this week.': '今個星期未有即將到期項目。',
  'Check now': '立即檢查',
  'Checking...': '檢查中⋯',

  /* Ask / Chat */
  'Hi! Ask me about your classes and deadlines.': '你好！可以問我有關課堂、日程同截止日期嘅事。',
  'Hi! Ask me about your tasks, bills, and schedule.': '你好！可以問我有關日程、賬單同待辦事項嘅事。',
  'Type in English, 中文 or 廣東話. You can also tap one of these:': '可以用中文、廣東話或英文輸入，亦可以直接撳下面嘅快捷問題：',
  "What's due this week?": '今個星期有咩要交？',
  'Make me a study plan': '幫我排溫書時間表',
  'What can you do?': '你可以做啲咩？',
  'Ask in English, 中文 or 廣東話': '用中文、廣東話或英文發問',
  'Done': '完成',
  'End call': '結束通話',

  /* Privacy & Live Graph */
  'Back to Settings': '返回設定',
  'Privacy': '私隱',
  'Runs on': '運行位置',
  'This PC only, 127.0.0.1': '僅限本機（127.0.0.1）',
  'Model': '模型',
  'Graphics memory': '顯示卡記憶體',
  'Not available': '不適用',
  'Sending email': '發送電郵',
  'To Outlook Drafts only': '僅儲存至 Outlook 草稿',
  'Paying and transfers': '付款與轉賬',
  'Not built in': '並無內置',
  'How mail is checked': '訊息檢查流程',
  'No runs yet': '尚未執行',
  'Ingest': '讀取',
  'Triage': '篩選',
  'Extract': '擷取',
  'Verify': '驗證',
  'Scout': '查核',
  'Commit': '儲存',
  'Quarantine': '隔離區',
  'Read steps': '只讀步驟',
  'Saved steps': '本機儲存',
  'Waiting for you': '等待你批核',
  'Quarantined': '已隔離',
  'Valid': '有效',
  'Expand live graph': '展開即時流程圖',
  'Test injection attack': '測試提示詞注入攻擊',
  'Live pipeline': '即時處理流程',
  'Events': '事件紀錄',
  'Counts only': '僅顯示次數',

  /* Lock screen */
  'Vault locked': '保險庫已鎖定',
  'Enter your PIN to unlock Finance, Personal details, and saved secrets.': '請輸入 PIN 碼以解鎖財務、個人資料及已儲存密鑰。',
  'Enter your PIN to unlock Finance, Personal details, and saved secrets. Home and Chat stay open.': '請輸入 PIN 碼以解鎖財務、個人資料及已儲存密鑰。主頁同對話會保持開啟。',
  'Your databases and saved secrets are encrypted on disk. Enter your PIN or passphrase to unlock.': '你嘅資料庫同密鑰已喺磁碟加密。請輸入 PIN 碼或密碼解鎖。',
  'Enter 4–6 digit PIN': '輸入 4–6 位 PIN 碼',
  'Unlock': '解鎖',
  'Cancel': '取消',
  'Enter your PIN.': '請輸入 PIN 碼。',
  'Unlocking...': '正在解鎖⋯',
  'Incorrect PIN.': 'PIN 碼不正確。',
  'Could not reach the local server.': '無法連線至本機伺服器。',

  /* Settings — top sections & Look */
  'Look': '外觀與語言',
  'Language': '語言',
  'Colours': '配色',
  'Same as Windows': '跟隨 Windows',
  'Dark': '深色',
  'White': '淺色',
  'My colour': '自訂顏色',
  'Choose your colour': '揀選顏色',
  'Moving water': '動態背景',
  'Page width': '頁面闊度',
  'Normal': '標準',
  'Wide': '闊版',
  'On': '開',
  'Off': '關',
  'Reminders': '提醒',
  'Work in the background': '背景自動運作',
  'Running, and starts when you sign in.': '運行中，開機登入時會自動啟動。',
  'Running until you turn off the PC.': '運行中，直到關閉電腦。',
  'Starts the next time you sign in.': '下次登入電腦時自動啟動。',
  'Off. Nothing is checked while the app is closed.': '已關閉。關閉程式後唔會自動檢查。',
  'Mail account': '電郵帳戶',
  'Talk to the AI': '對話與操作',
  'Setup checklist': '設定清單',

  /* Settings — folds & sub-sections */
  'AI files': 'AI 模型檔案',
  'The files the AI runs from, and extras': '本機 AI 模型與附加組件',
  'Mail sorting expert': '電郵分類專家',
  'Websites': '網站與通訊',
  'Agent Chrome and the sites I read for you': 'Agent Chrome 同自動讀取嘅網站（含 WhatsApp Web）',
  'Agent Chrome': 'Agent Chrome',
  'Sites': '網站清單',
  'Grades': '成績',
  'Mail': '電郵',
  'Sending, your notes folder, newsletters and skipped mail': '發送設定、筆記資料夾、宣傳郵件同已略過郵件',
  'Email sending and notes folder': '電郵發送與筆記資料夾',
  'Newsletters and promo senders': '宣傳郵件與寄件人',
  'Skipped mail \u2014 was this right?': '已略過電郵——判斷啱唔啱？',
  'What I\u2019ve learned': '助手已記住嘅規則',
  'Discord': 'Discord 機械人',
  'Talk to me from your phone': '喺手機透過 Discord 接收摘要同發問',
  'Discord bot': 'Discord 機械人',
  'Discord detail': 'Discord 顯示詳情',
  'Who can talk to your bot': '邊個可以同機械人對話',
  'Your data and privacy': '你的資料與私隱',
  'See, save or delete what I keep': '查看、匯出或刪除本機儲存嘅資料',
  'Personal details': '個人資料',
  'Memory': '記憶',
  'How I behave': '助手風格',
  'My data': '我的資料',
  'Health export': '健康紀錄匯出',
  'Account vaults': '帳戶保險庫',
  'What I did': '操作紀錄',
  'For experts': '進階設定',
  'Skills, recordings, checks and technical details': '自訂技能、合規檢查同技術詳情',
  'Skills': '自訂技能',
  'Lecture transcripts': '課堂逐字稿',
  'Portal test pages': '網站測試頁',
  'This PC': '呢部電腦',
  'Data-protection check': '私隱合規自檢',
  'Pipeline runs': '執行紀錄',
  'Open the privacy page': '開啟私隱頁面',
  'What the AI did, what left this PC, and how your mail is checked.': '查看 AI 做過乜、邊啲連線離開咗本機，以及訊息檢查流程。',
  'Parts running': '運作中模組',
  'Detail': '詳情',
  'No data yet': '暫無資料',
  'Pass': '通過',
  'Fail': '未通過',

  /* Common actions & Schedule / Vault / Friends */
  'Save': '儲存',
  'Saved': '已儲存',
  'Saved.': '已儲存。',
  'Edit': '編輯',
  'Delete': '刪除',
  'Add': '新增',
  'Add site': '新增網站',
  'Remove': '移除',
  'Close': '關閉',
  'Undo': '還原',
  'Approve': '批准',
  'Decline': '拒絕',
  'Skip': '略過',
  'Snooze': '延後',
  'Why?': '點解？',
  'This is fine': '呢個冇問題',
  'Open to sign in': '開啟並登入',
  'Start Agent Chrome': '啟動 Agent Chrome',
  'Close and restart': '關閉並重啟',
  'Refresh': '重新整理',
  'Export': '匯出',
  'Import': '匯入',
  'Restore': '還原備份',
  'Working...': '處理中⋯',
  'Loading...': '載入中⋯',
  'Calendar': '日曆',
  'Study plan': '溫書計劃',
  'Finance': '財務保險庫',
  'Health': '健康紀錄',
  'Opportunities': '活動與機會',
  'Tasks': '定時任務',
  'Add an event': '新增日程',
  'Connect a calendar': '連接日曆',
  'Bring in a calendar file': '匯入 .ics 日曆檔',
  'Add a day': '新增今日紀錄',
  'Download my data': '下載我的資料',
  'Restore from a file': '由備份檔還原',
  'Delete everything': '刪除全部資料',
  'Open the setup guide': '開啟設定精靈',
  'Clear chat': '清除對話',
  'Use Outlook': '使用 Outlook',
  'Open Outlook to sign in': '開啟 Outlook 登入',
  'Or read through Gmail forwarding': '或透過 Gmail 轉寄讀取',
  'Teach': '教佢點行',
  'no date': '未有日期',

  /* Setup guide / Welcome */
  'Never miss a deadline': '唔再漏睇任何重要期限',
  'I read your school email and course sites, find what is due and when, and show it in one place.': '我會幫你讀取學校電郵同課程網站，搵出各項截止日期，集中喺同一頁顯示。',
  'I read your email and the websites you choose, find what is due and when, and show it in one place.': '我會幫你讀取電郵同你揀選嘅網站（包括 WhatsApp Web），搵出重要事項同截止日期，集中喺同一頁顯示。',
  'Your mail is read on this PC only. The AI runs here too, so nothing you receive is sent to a cloud AI.': '所有訊息只會喺你部電腦讀取，AI 亦喺本機運行，唔會將任何內容傳送到雲端 AI。',
  'Setting up takes three things: the AI, your school sign-in, and a first check. You can skip any of them.': '初次設定只需三步：本機 AI、登入學校帳戶，以及首次檢查。每一步都可以先略過。',
  'Setting up takes three things: the AI, your email sign-in, and a first check. You can skip any of them.': '初次設定只需三步：本機 AI、登入電郵帳戶，以及首次檢查。每一步都可以先略過。',
  'Start': '開始',
  'Next': '下一步',
  'Back': '上一步',
  'Finish': '完成',
  'Set up later': '遲啲再設定',
  'Who are you?': '你目前嘅身份係？',
  'Pick one. It only changes what I show you, and you can change it later: just tell the AI, for example "I am retired now".': '揀一個最貼合你嘅身份。呢個設定只會調整介面顯示，之後隨時可以喺對話度講一聲更改。',
  'Student': '學生',
  'Working': '在職人士',
  'Parent or family': '家長／家庭',
  'Retired': '退休人士',
  'Something else': '其他',
  'Set up the AI': '設定本機 AI',
  'The AI is what reads your messages and answers your questions.': '本機 AI 會幫你閱讀訊息、識別詐騙同回答問題。',
  'Connect your school': '連接學校帳戶',
  'Your websites': '你嘅網站',
  'Connect': '連接',
  'Study tools': '學習工具（課程、時間表、成績）',
  'Show study tools (courses, timetable, grades)': '顯示學習工具（課程、時間表、成績）',
  'Studying and working at the same time? Pick Working and tick Show study tools.': '一邊返工一邊讀書？揀「在職人士」再剔選「顯示學習工具」就得。',
  "Hi! Ask me what is coming up, or ask me to remind you.": '你好！可以問我嚟緊有咩安排，或者叫我提醒你。',
  "What's on this week?": '今個星期有咩安排？',
  'Remind me to...': '提醒我⋯'
};

function tr(s) {
  if (uiLang !== 'zh-HK' || s === undefined || s === null) return String(s === undefined || s === null ? '' : s);
  var str = String(s);
  if (Object.prototype.hasOwnProperty.call(ZH_UI, str)) return ZH_UI[str];
  var m;
  if ((m = /^Not changed: (.*)$/.exec(str))) return '未有變更：' + m[1];
  if ((m = /^Could not check that screenshot: (.*)$/.exec(str))) return '無法檢查截圖：' + m[1];
  if ((m = /^Could not check that message: (.*)$/.exec(str))) return '無法檢查訊息：' + m[1];
  if ((m = /^Step (\d+) of (\d+)$/.exec(str))) return '第 ' + m[1] + ' 步（共 ' + m[2] + ' 步）';
  if ((m = /^(\d+) of (\d+)$/.exec(str))) return m[1] + ' / ' + m[2];
  if ((m = /^in (\d+) days?$/.exec(str))) return m[1] + ' 日後';
  if ((m = /^(\d+) days? left$/.exec(str))) return '仲有 ' + m[1] + ' 日';
  if ((m = /^from: (.*)$/.exec(str))) return '來源：' + m[1];
  return str;
}

function _i18nText(node) {
  if (!node) return;
  if (node.dataset.enText === undefined) node.dataset.enText = node.textContent;
  node.textContent = uiLang === 'zh-HK' ? tr(node.dataset.enText) : node.dataset.enText;
}

function _i18nPh(node) {
  if (!node) return;
  if (node.dataset.enPh === undefined) node.dataset.enPh = node.getAttribute('placeholder') || '';
  node.setAttribute('placeholder', uiLang === 'zh-HK' ? tr(node.dataset.enPh) : node.dataset.enPh);
}

function applyStaticI18n() {
  root.lang = uiLang === 'zh-HK' ? 'zh-Hant-HK' : 'en';
  /* Sidebar nav & status */
  $$('#nav button > span:last-of-type').forEach(_i18nText);
  _i18nText(document.querySelector('.status .onpc'));
  _i18nText($('data-tag'));
  _i18nText($('offline-tag'));
  _i18nText($('lock-btn'));

  /* Home buttons, headings & scam check box */
  ['collect-now', 'scam-check-open', 'scam-check-run', 'scam-check-img-btn', 'scam-check-clear',
   'nd-title', 'home-setup', 'nx-more', 'talk-cut', 'talk-end',
   'privacy-back', 'last-run', 'a-tag', 'lock-title', 'lock-desc', 'lock-submit', 'lock-cancel'
  ].forEach(function (id) { _i18nText($(id)); });

  _i18nText(document.querySelector('#scam-check-box h3'));
  _i18nText(document.querySelector('#scam-check-box > p'));
  _i18nText(document.querySelector('#next-box > .label'));
  $$('#v-home .home-sec > h2').forEach(_i18nText);
  _i18nText(document.querySelector('#chat-hello .hello-title'));
  _i18nText(document.querySelector('#chat-hello > div:nth-child(2)'));
  $$('#chat-hello .chip').forEach(_i18nText);
  _i18nText(document.querySelector('#v-privacy h1'));
  _i18nText(document.querySelector('#v-privacy .week-head h2'));
  $$('#v-privacy .kv > span:first-child').forEach(_i18nText);
  $$('#v-privacy .stage').forEach(_i18nText);
  $$('#v-privacy .counter > span').forEach(_i18nText);
  _i18nText(document.querySelector('#v-graph h1'));
  _i18nText(document.querySelector('#v-graph .week-head h2'));
  _i18nText(document.querySelector('#v-graph .week-head .label'));

  /* Placeholders */
  _i18nPh($('scam-check-input'));
  _i18nPh($('chat-input'));
  _i18nPh($('lock-pass'));

  $$('#lang-seg button').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.value === uiLang)); });
}

function setUiLang(code) {
  var next = code === 'zh-HK' ? 'zh-HK' : 'en';
  uiLang = next;
  storeSet('cs.lang', uiLang);
  applyStaticI18n();
  if (typeof appBooted !== 'undefined' && appBooted) {
    if (typeof loadHome === 'function' && (S.view === 'home' || S.view === 'ask')) loadHome();
    if (typeof route === 'function') route();
    if (typeof placeLenses === 'function') requestAnimationFrame(placeLenses);
  }
}

function initUiLang() {
  applyStaticI18n();
}
