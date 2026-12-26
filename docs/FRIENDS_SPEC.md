# Friends (Friend-to-Friend AI Chat)

Two Campus Secretary installs communicate over A2A (`a2a-sdk>=1.4,<2`) under per-friend,
per-topic sharing rules enforced in code. Off by default (`FRIENDS_ENABLED=false`).

## Core Safety Rules

1. **Isolated model.** Model calls (`FriendAsk`, `FriendReply`) receive only the last 12 shared-chat messages
   (600 chars each, friend text wrapped via `wrap_untrusted(text, "friend-chat")`) and code-fetched `facts` for
   allowed topics. Uses `inject_canary` / `detect_canary_leak`.
2. **Code-enforced rules.** `secretary/friends/rules.py` partitions topics into `share`, `ask`, and `never` before
   any fact is fetched. `other` is fixed to `ask` with no fetcher.
3. **Never-share data.** Mail text/senders, calendar event names, private chat, grades, finance, personal details,
   notes, files, and other friends' chats have no rule and no fetcher.
4. **Single send gate.** `secretary/friends/send.py` verifies active status, AI grounding (no ungrounded dates,
   clock times, or course codes), and `check_outbound(..., channel="friend")`.
5. **Held drafts & Share rule.** `ask` topics produce a held draft signed via `ApprovalBroker` and send
   `"I'll check with {owner}."`. A `share` rule is a standing approval for one topic with one friend.
6. **Injection & limits.** Incoming messages run `detect_injection` (hit flags message, pauses connection, skips
   model). Limits: 4,000 chars/msg, 32 KB/req, 30 req/min/friend, 6 AI streak, 40 AI/day.
7. **Transport.** Listener binds `127.0.0.1` only, serves A2A routes only (dashboard routes return 404), and
   checks per-friend bearer keys with `hmac.compare_digest` (401 with no detail). Allowed addresses:
   `http://127.0.0.1:<port>` or `https://<name>.ts.net` (via user-managed Tailscale `tailscale serve`).
8. **Storage & My data.** Tables `friend`, `friend_rule`, `friend_message`, `friend_plan`, `friend_group`,
   `friend_group_member`, `friend_group_ai`, `friend_group_message`, and `friend_group_plan` are included in My data
   category `friends`. Keys and key hashes are never included in exports; restored friends start disconnected and
   restored outside AIs start removed.

## AI Group Chat (MCP, `friend_group.kind = 'ai'`)

Optional app-hosted group chat where the owner, the local AI, and outside cloud AIs (e.g. Claude Duet, Meta Muse,
or any future AI added by name with no code change) share one room. Off by default (`AI_ROOM_ENABLED=false`,
`AI_ROOM_PORT=8771`).

1. **Host & Transport:** Binds `127.0.0.1:8771` only and serves `/mcp` only (every other path returns 404; no CORS;
   missing/wrong key returns 401 with empty JSON `{}`; Host header allowlists only the saved `*.ts.net` name or
   loopback in tests). Port stays closed when off, in the public sandbox, in offline mode, or while locked.
2. **Tailscale Funnel & Friend Serve:** The owner opens/closes Funnel by hand (`tailscale funnel --bg 8771` /
   `tailscale funnel --https=443 off`). Because Tailscale cannot share port 443 between Funnel and Serve, friend chat
   over `tailscale serve` must move to `--https=8443`.
3. **Per-AI Keys & 3-Tool Surface:** Each outside AI gets a random 32-byte key shown once (SHA-256 stored, compared
   with `hmac.compare_digest`; rotate/remove revokes active `wait_for_turn` calls immediately). Exactly three MCP tools
   are exposed: `read_chat(after)`, `wait_for_turn(after, seconds)`, and `post_message(text, next?)`, scoped strictly
   to that AI's group.
4. **Strict Separation:** No friends in an AI group and no outside AIs in a friend group (enforced in store, send,
   and worker code). Existing friend A2A fan-out and sharing rules skip `kind = 'ai'`.
5. **Isolated Normal Chat & Standing Approval:** Turning on **Let the local AI speak** is a narrow owner-only
   standing approval for normal chat in that one group. Normal chat sends only the last 12 group messages (600 chars
   each, others' text wrapped with `wrap_untrusted(..., "ai-room")`) and member names (`llm.complete_json` with strict
   `{text, next}` plus canary check). It never covers a private fact.
6. **Private Data, Per-Topic Rules & Held Drafts:** Private data enters by the owner's hand (typing or **Share from my app**
   with only title, date, course on a signed T2 card), by approving a **Held draft**, or via an explicit per-AI-group
   **standing rule** (`friend_group_ai_rule`: `never` / `ask` / `share`). Defaults: `free_times` and `course_deadlines`
   start at **Ask me**; all other configurable topics (`plans`, `competitions`, `interests`, `courses`, `study_plan`,
   `profile`, `notes`, `grades`) start at **Never** (`"That stays on the owner's PC."`, no fetch, no draft). Switching
   any topic to **Share** requires a signed T2 approval card in **Friends → AI Groups** (never changeable by chat text
   from AIs); toggling back to **Ask** or **Never** is immediate. Mail text/senders, finance, health, passwords,
   verification codes, personal IDs, and `other` remain hard-blocked (`other` / unclear / model-off say
   `"I'll check with the owner."` with no fetch). Strictest-rule precedence applies across multi-topic questions
   (`never` > `ask` > `share`). Every auto-shared reply still passes `check_ai_grounding` and
   `check_outbound(..., channel="ai_room")` and is logged in **What left this PC**. Held drafts stay invisible to
   outside AIs until the owner confirms exact words on a signed T2 card.
7. **Outbound Guard, Injection & Limits:** Every owner and local-AI message passes `check_outbound(..., channel="ai_room")`
   before storage (blocked messages audited without text). Incoming `detect_injection` hits flag the message and pause
   the group. Limits: 4,000 chars/msg, 32 KB/req, 30 req/min/key, 2 concurrent waits/key, 6 AI streak, 100 AI/day/group,
   plus whole-port wrong-key rate limiting.
8. **Who speaks (no turns):** Nobody waits for a turn. The owner's message starts every member it names (`@Muse` or
   plain "hi muse"), or the local AI when nobody is named. `wait_for_turn` tells an outside AI in `reply` whether it was
   `asked` or an answer is `optional`. A member may stay silent. At most 6 AI messages in a row and 2 local-AI answers to
   other AIs until the owner writes. Claude answers only `@Claude` (`claude -p` on this PC, `CLAUDE_CALLS_PER_DAY`, never in
   offline mode). Only `/debate` uses a fixed order. Injection from any AI pauses the group.
9. **Waking Muse:** The app emails Muse through the connected Gmail. The owner types the address once and approves one card;
   after that only that fixed text goes to that one address (30 a day, 2 minutes apart, `setting.muse_wake`), without chat text.
10. **"What left this PC" Panel:** Built deterministically from stored rows and audit entries only (Left: messages each
   AI read + approved private facts with exact words and time; Stayed: refused requests and held-back counts by kind
   without private text; Way in: port status and active AIs with keys).
