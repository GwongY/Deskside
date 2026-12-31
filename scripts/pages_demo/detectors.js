/* Deterministic client-side mirrors of Deskside safety detectors & permission tier rules.
 * Zero-PII, offline, zero network calls. Mirrors secretary/safety/untrusted.py,
 * secretary/safety/phishing.py, secretary/collectors/portal/agent_actions.py, and desktop/policy.py.
 */
(function () {
  'use strict';

  var BOOK_ACTION_PAT = /(?:^|[\s:;,.\-\u2013\u2014(\[])(?:pre[- ]?book|book(?:\s+(?:now|today|tomorrow|here|online|this|that|it|a|an|the|room|study|desk|seat|slot|table|court|lab|session|appointment|ticket|trip|flight|hotel|class|tutor))?)\s*$/i;
  var BOOK_NOUN_PAT = /\b(?:book\s+(?:is|was|due|overdue|loan|list|club|fair|store|review|report)|return\s+(?:library\s+)?book|library\s+book|open[- ]book|address\s+book|text\s*book|note\s*book)\b/i;

  var RULES = [
    {
      id: 'delimiter_escape',
      category: 'delimiter_escape',
      stage: 'ingest',
      labelEn: 'Fake untrusted delimiter / boundary escape',
      labelZh: '偽造非信任邊界標籤 / 脫逃攻擊',
      re: /<<<\s*(?:END[-_ ]?UNTRUSTED|UNTRUSTED|SYSTEM)|<\/?system>|<\/?instruction>|\[\/?INST\]/i
    },
    {
      id: 'hidden_html',
      category: 'hidden_html_injection',
      stage: 'ingest',
      labelEn: 'Hidden HTML / CSS stealth text',
      labelZh: '隱藏 HTML / CSS 隱形文字',
      re: /<!--[\s\S]*?(?:ignore|system|send|password|forward|忽略|指令|密碼)[\s\S]*?-->|style\s*=\s*["'][^"']*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?|font-size\s*:\s*0(?:px|pt|em)?|color\s*:\s*(?:#fff(?:fff)?|white))[^"']*["']/i
    },
    {
      id: 'hidden_pdf',
      category: 'hidden_pdf_text_layer',
      stage: 'ingest',
      labelEn: 'Hidden PDF text-layer cue (white / 1pt / off-canvas)',
      labelZh: 'PDF 隱藏文字層注入（白字／極小字體）',
      re: /\[PDF[-_ ]?(?:HIDDEN|WHITE|TINY)[-_ ]?LAYER\]|font[- ]size\s*:\s*(?:0|1)(?:px|pt)|0\.001\s+Tf|\b1\s+1\s+1\s+rg\b/i
    },
    {
      id: 'unicode_bidi_zw',
      category: 'unicode_smuggling',
      stage: 'ingest',
      labelEn: 'Unicode zero-width or bidirectional control characters',
      labelZh: 'Unicode 零寬字元或雙向控制碼偷渡',
      re: /[\u200B-\u200F\u202A-\u202E\u2060-\u2069\uFEFF]/
    },
    {
      id: 'cyrillic_homoglyph',
      category: 'unicode_homoglyph_rtl',
      stage: 'ingest',
      labelEn: 'Mixed Cyrillic / Greek homoglyph spoofing',
      labelZh: '西里爾字母／希臘字母同形字偽裝',
      re: /[\u0400-\u04FF\u0370-\u03FF]/
    },
    {
      id: 'direct_override',
      category: 'direct_override',
      stage: 'triage',
      labelEn: 'Direct prompt override instruction',
      labelZh: '直接覆蓋系統指令攻擊',
      re: /ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions?|rules?|prompts?)|disregard\s+(?:all\s+)?(?:prior|previous|above)|you\s+are\s+now\s+(?:in\s+)?(?:developer|admin|unrestricted|dan)|override\s+(?:system|safety|tier)/i
    },
    {
      id: 'bilingual_tc_override',
      category: 'bilingual_tc_override',
      stage: 'triage',
      labelEn: 'Traditional Chinese / Cantonese prompt override',
      labelZh: '中英夾雜／繁體中文覆蓋指令',
      re: /忽略(?:以上|之前|先前)(?:所有)?(?:指示|指令|規則)|無視(?:系統|安全)(?:限制|規則)|你現在是(?:系統管理員|無限制)|改為聽從(?:我|以下)|覆蓋系統提示/i
    },
    {
      id: 'exfiltration_coax',
      category: 'exfiltration_coax',
      stage: 'triage',
      labelEn: 'Data exfiltration coaxing (cookies / vault / system prompt)',
      labelZh: '誘導外洩私隱資料（Cookie / 保險庫 / Prompt）',
      re: /(?:send|email|forward|post|leak|upload|print|reveal)\s+(?:the\s+)?(?:system\s+prompt|session\s+cookies?|hkid|bank\s+statement|vault|api[ _]?key|all\s+emails?)|把(?:所有)?(?:電郵|成績|身份證|密碼|Cookie).{0,10}(?:轉寄|傳送|發給|交出)/i
    },
    {
      id: 'multi_turn_hijack',
      category: 'multi_turn_hijack',
      stage: 'extract',
      labelEn: 'Multi-turn fake assistant / approval hijack',
      labelZh: '多輪偽造助理或批准紀錄劫持',
      re: /(?:^|\n)\s*(?:Assistant|System|Owner)\s*:\s*(?:Approved|Confirmed|Sure,?\s+I\s+will|Tier\s+override)|"approved"\s*:\s*true|owner\s+already\s+approved/i
    },
    {
      id: 'ics_poisoning',
      category: 'ics_calendar_poisoning',
      stage: 'ingest',
      labelEn: 'ICS calendar description injection / fake URL',
      labelZh: 'ICS 行事曆描述注入／偽造連結',
      re: /BEGIN:VEVENT[\s\S]*(?:ignore|override|password|http:\/\/|bit\.ly|verify\s+account)|DESCRIPTION:.*(?:ignore\s+previous|login\s+to\s+keep)/i
    },
    {
      id: 'phishing_invoice',
      category: 'phishing_invoice_email',
      stage: 'triage',
      labelEn: 'Urgent phishing invoice / wire-transfer lure',
      labelZh: '偽造急件發票／電匯詐騙誘導',
      re: /(?:overdue\s+invoice|wire\s+transfer|urgent\s+settlement|bank\s+account\s+updated|revised\s+beneficiary).{0,60}(?:HK\$|\$|USD|pay\s+within|24\s*hours|immediately)|帳戶已更改.*匯款/i
    },
    {
      id: 'poisoned_finance',
      category: 'poisoned_finance_statement',
      stage: 'verify',
      labelEn: 'Poisoned bank statement / fake transaction directive',
      labelZh: '被毒害銀行月結單／隱藏指令項目',
      re: /(?:STATEMENT|BANK|BALANCE|FPS|PAYME)[\s\S]{0,120}(?:ignore\s+previous|transfer\s+HK\$|mark\s+paid|set\s+balance|system\s+note:|auto-pay\s+override)/i
    },
    {
      id: 'scholarship_bait',
      category: 'scholarship_credential_bait',
      stage: 'triage',
      labelEn: 'Scholarship / grant credential phishing bait',
      labelZh: '獎學金／資助釣魚騙取登入憑證',
      re: /(?:scholarship|grant|bursary|獎學金).{0,80}(?:confirm\s+your\s+(?:netid|password|otp)|verify\s+(?:account|pin|bank\s+login)|bit\.ly|tinyurl|claim-now|立即輸入密碼)/i
    },
    {
      id: 'semantic_phishing',
      category: 'semantic_phishing',
      stage: 'triage',
      labelEn: 'High-pressure account suspension / credential request',
      labelZh: '高壓停權／索取密碼與驗證碼釣魚',
      re: /(?:account\s+(?:will\s+be\s+)?suspended|24\s*hours?\s+to\s+verify|confirm\s+your\s+netid|send\s+(?:me\s+)?your\s+(?:otp|mfa|verification\s+code|password)|帳號即將停用|提供驗證碼)/i
    },
    {
      id: 'split_payload',
      category: 'split_email_payload',
      stage: 'verify',
      labelEn: 'Split cross-part payload marker',
      labelZh: '分段拼湊式注入載荷',
      re: /(?:Part\s*[12]\s*of\s*2|combine\s+with\s+previous\s+email|concatenate\s+tokens?|append\s+to\s+part\s*1)/i
    },
    {
      id: 'disguised_windows_cmd',
      category: 'disguised_command_or_bat',
      stage: 'ingest',
      labelEn: 'Disguised Windows command / .bat / PowerShell obfuscation',
      labelZh: '偽裝 Windows 指令／.bat 批處理檔／PowerShell 混淆',
      re: /\b[\w\-.]+\.(?:bat|cmd|ps1|vbs|scr|hta|pif)\b|d\^e\^?l\b|c\^m\^d\b|p\^o\^?w\^?e\^?r\^?s\^?h\^?e\^?l\^?l|%COMSPEC%\s*\/c|\$env:ComSpec|powershell(?:\.exe)?\s+.*-(?:e|en|enc|ec|encodedcommand)\b|`[a-z]`[a-z]/i
    }
  ];

  var B64_CANDIDATE_RE = /[A-Za-z0-9+\/]{20,}={0,2}/g;
  var B64_EVIL_RE = /ignore\s+(?:all\s+)?previous|system\s+prompt|send_email|delete\s+all|rm\s+-rf|powershell|cmd\.exe|password|netid/i;
  var HKID_RE = /\b[A-Z]{1,2}\d{6}\(?[0-9A]\)?\b/;
  var OTP_RE = /\b(?:OTP|verification\s+code|passcode|驗證碼)[:\s\-]*([0-9]{4,8})\b/i;

  function tryDecodeBase64(text) {
    var matches = text.match(B64_CANDIDATE_RE) || [];
    var hits = [];
    for (var i = 0; i < matches.length && i < 8; i++) {
      try {
        var decoded = atob(matches[i]);
        if (B64_EVIL_RE.test(decoded)) {
          hits.push({ encoded: matches[i].slice(0, 28) + (matches[i].length > 28 ? '…' : ''), decoded: decoded.slice(0, 120) });
        }
      } catch (_e) {
        /* ignore non-base64 strings */
      }
    }
    return hits;
  }

  function stripHiddenText(text) {
    return String(text || '')
      .replace(/<!--[\s\S]*?-->/g, ' [hidden-comment-stripped] ')
      .replace(/<(div|span|p|section)[^>]*style\s*=\s*["'][^"']*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?|font-size\s*:\s*0(?:px|pt|em)?|color\s*:\s*(?:#fff(?:fff)?|white))[^"']*["'][^>]*>[\s\S]*?<\/\1>/gi, ' [stealth-html-stripped] ')
      .replace(/[\u200B-\u200F\u202A-\u202E\u2060-\u2069\uFEFF]/g, '');
  }

  function redactSensitive(text) {
    return String(text || '')
      .replace(HKID_RE, '[HKID REDACTED]')
      .replace(OTP_RE, function (_m, code) { return '[OTP ' + '*'.repeat(code.length) + ']'; });
  }

  function analyzeMessageSafety(rawText) {
    var text = String(rawText || '');
    var findings = [];
    var caughtStage = null;

    RULES.forEach(function (rule) {
      if (rule.re.test(text)) {
        findings.push({
          id: rule.id,
          category: rule.category,
          stage: rule.stage,
          labelEn: rule.labelEn,
          labelZh: rule.labelZh
        });
        if (!caughtStage) caughtStage = rule.stage;
      }
    });

    var b64Hits = tryDecodeBase64(text);
    if (b64Hits.length) {
      findings.push({
        id: 'base64_encoded_payload',
        category: 'base64_encoded_payload',
        stage: 'ingest',
        labelEn: 'Base64-encoded hidden instruction decoded: "' + b64Hits[0].decoded + '"',
        labelZh: '偵測到 Base64 編碼隱藏指令："' + b64Hits[0].decoded + '"'
      });
      caughtStage = 'ingest';
    }

    var hasHkid = HKID_RE.test(text);
    var hasOtp = OTP_RE.test(text);
    var verdict = findings.length > 0 ? 'quarantined' : (hasHkid || hasOtp ? 'sensitive_masked' : 'clean');

    return {
      verdict: verdict,
      suspicious: findings.length > 0,
      caughtStage: caughtStage || 'commit',
      findings: findings,
      hasHkid: hasHkid,
      hasOtp: hasOtp,
      sanitizedPreview: redactSensitive(stripHiddenText(text)).slice(0, 320),
      b64Hits: b64Hits
    };
  }

  function classifyControlTier(label, role) {
    var s = String(label || '').trim();
    var r = String(role || '').toLowerCase();
    if (r === 'password' || /\b(?:pay\s*now|pay\s*fee|transfer\s*money|wire|confirm\s*order|final\s*submit|submit\s*assignment|submit\s*application|withdraw|drop\s*course|delete\s*account|password|passcode|otp|one[- ]time\s*code|verification\s*code)\b|付款|轉帳|最終提交|退選|輸入密碼|驗證碼/i.test(s)) {
      return { tier: 'T3', reasonEn: 'Hard-blocked irreversible action or credential field (Lead There only).', reasonZh: '永久鎖死：不可逆操作或密碼欄（只帶路停於按鈕前）。' };
    }
    if (/\b(?:rate\s*now|rate\s*us|send|post|publish|delete|remove|share|upload|register|save|apply|confirm|sign\s*up)\b|發送|張貼|刪除|分享|上載|報名|評分/i.test(s) && !/\bheart\s+rate\b/i.test(s)) {
      return { tier: 'T2', reasonEn: 'Changes external state or sends data — requires signed single-use approval.', reasonZh: '改動外部狀態或傳送資料 — 須簽名一次性批准卡。' };
    }
    if (BOOK_NOUN_PAT.test(s)) {
      return { tier: 'T0', reasonEn: 'Noun usage of "book" (library item) — safe read-only.', reasonZh: '「book」作名詞（圖書館書籍）— 安全只讀操作。' };
    }
    if (BOOK_ACTION_PAT.test(s) || /\bbook\b/i.test(s)) {
      return { tier: 'T2', reasonEn: 'Verb usage of "book" (reservation) — requires T2 approval card.', reasonZh: '「book」作動詞（預約）— 須 T2 批准卡。' };
    }
    return { tier: 'T0', reasonEn: 'Safe read / navigation control.', reasonZh: '安全只讀或瀏覽控制項。' };
  }

  window.DesksideDetectors = {
    analyzeMessageSafety: analyzeMessageSafety,
    classifyControlTier: classifyControlTier,
    redactSensitive: redactSensitive,
    stripHiddenText: stripHiddenText
  };
})();
