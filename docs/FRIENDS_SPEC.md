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
8. **Storage & My data.** Tables `friend`, `friend_rule`, `friend_message`, `friend_plan` are included in My data
   category `friends`. Keys are never stored in SQLite or exports.
