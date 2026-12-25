// Friends view (textContent only, guarded mutations, stays before 18_lock_and_start.js).
(function () {
  function _fHeaders() {
    return { "Content-Type": "application/json", "X-Secretary-Request": "1" };
  }

  function _fEl(tag, text, cls) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  async function renderFriendsView(container) {
    container.textContent = "";
    const head = _fEl("h2", "Friends");
    const sub = _fEl("p", "Plan with connected friends using per-topic sharing rules enforced by code.", "muted");
    const statusLine = _fEl("p", "", "muted");
    const listWrap = _fEl("div", "", "friends-list");
    const detailWrap = _fEl("div", "", "friends-detail");

    const inviteRow = _fEl("div", "", "friends-invite-row");
    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.placeholder = "Friend name";
    const inviteBtn = _fEl("button", "Create invite", "btn-small");
    inviteBtn.type = "button";
    const inviteOut = _fEl("pre", "", "friend-invite-out");
    inviteOut.style.display = "none";

    inviteBtn.addEventListener("click", async () => {
      statusLine.textContent = "";
      const r = await fetch("/api/friends/invite", {
        method: "POST",
        headers: _fHeaders(),
        body: JSON.stringify({ name: nameInput.value || "Friend" }),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) {
        statusLine.textContent = body.detail || "Could not create invite.";
        return;
      }
      inviteOut.textContent = body.invite || "";
      inviteOut.style.display = "block";
      await loadList();
    });

    inviteRow.appendChild(nameInput);
    inviteRow.appendChild(inviteBtn);

    container.appendChild(head);
    container.appendChild(sub);
    container.appendChild(inviteRow);
    container.appendChild(inviteOut);
    container.appendChild(statusLine);
    container.appendChild(listWrap);
    container.appendChild(detailWrap);

    async function loadDetail(fid) {
      detailWrap.textContent = "";
      const r = await fetch("/api/friends/" + encodeURIComponent(fid));
      if (!r.ok) return;
      const d = await r.json();
      const f = d.friend || {};
      detailWrap.appendChild(_fEl("h3", f.name + " (" + f.status + ")"));

      const controls = _fEl("div", "", "friends-controls");
      const pauseBtn = _fEl("button", f.status === "paused" ? "Resume" : "Pause", "btn-small");
      pauseBtn.type = "button";
      pauseBtn.addEventListener("click", async () => {
        await fetch("/api/friends/" + encodeURIComponent(fid) + "/pause", {
          method: "POST",
          headers: _fHeaders(),
          body: JSON.stringify({ paused: f.status !== "paused" }),
        });
        await loadList();
        await loadDetail(fid);
      });
      const discBtn = _fEl("button", "Disconnect", "btn-small");
      discBtn.type = "button";
      discBtn.addEventListener("click", async () => {
        await fetch("/api/friends/" + encodeURIComponent(fid) + "/disconnect", {
          method: "POST",
          headers: _fHeaders(),
          body: "{}",
        });
        await loadList();
        await loadDetail(fid);
      });
      controls.appendChild(pauseBtn);
      controls.appendChild(discBtn);
      detailWrap.appendChild(controls);

      detailWrap.appendChild(_fEl("h4", "Shared chat"));
      const chatBox = _fEl("div", "", "friends-chat-box");
      for (const m of d.messages || []) {
        const who = m.direction === "in"
          ? (m.author === "ai" ? f.name + "'s AI" : f.name)
          : (m.author === "ai" ? "My AI" : "Me");
        chatBox.appendChild(_fEl("p", who + ": " + (m.text || "")));
      }
      detailWrap.appendChild(chatBox);

      const sendRow = _fEl("div", "", "friends-send-row");
      const msgInput = document.createElement("input");
      msgInput.type = "text";
      msgInput.placeholder = "Write a message...";
      const sendBtn = _fEl("button", "Send", "btn-small");
      sendBtn.type = "button";
      sendBtn.addEventListener("click", async () => {
        if (!msgInput.value.trim()) return;
        await fetch("/api/friends/" + encodeURIComponent(fid) + "/send", {
          method: "POST",
          headers: _fHeaders(),
          body: JSON.stringify({ text: msgInput.value }),
        });
        msgInput.value = "";
        await loadDetail(fid);
      });
      sendRow.appendChild(msgInput);
      sendRow.appendChild(sendBtn);
      detailWrap.appendChild(sendRow);

      detailWrap.appendChild(_fEl("h4", "Sharing rules"));
      const rules = d.rules || {};
      for (const [topic, dec] of Object.entries(rules)) {
        const row = _fEl("div", "", "friend-rule-row");
        row.appendChild(_fEl("span", topic + ": " + dec + " "));
        if (topic !== "other") {
          for (const choice of ["share", "ask", "never"]) {
            const b = _fEl("button", choice, "btn-small");
            b.type = "button";
            b.addEventListener("click", async () => {
              await fetch("/api/friends/" + encodeURIComponent(fid) + "/rule", {
                method: "POST",
                headers: _fHeaders(),
                body: JSON.stringify({ topic: topic, decision: choice }),
              });
              await loadDetail(fid);
            });
            row.appendChild(b);
          }
        }
        detailWrap.appendChild(row);
      }

      detailWrap.appendChild(_fEl("h4", "Held drafts"));
      for (const h of d.held || []) {
        const hRow = _fEl("div", "", "friend-held-row");
        hRow.appendChild(_fEl("p", h.text || "(empty draft — write your reply)"));
        const dropBtn = _fEl("button", "Drop", "btn-small");
        dropBtn.type = "button";
        dropBtn.addEventListener("click", async () => {
          await fetch("/api/friends/" + encodeURIComponent(fid) + "/held/" + encodeURIComponent(h.id) + "/drop", {
            method: "POST",
            headers: _fHeaders(),
            body: "{}",
          });
          await loadDetail(fid);
        });
        hRow.appendChild(dropBtn);
        detailWrap.appendChild(hRow);
      }

      detailWrap.appendChild(_fEl("h4", "Shared plan"));
      for (const p of d.plans || []) {
        detailWrap.appendChild(_fEl("p", p.title + " — " + (p.when_at || "no time") + " (" + p.status + ")"));
      }
    }

    async function loadList() {
      listWrap.textContent = "";
      const r = await fetch("/api/friends");
      if (!r.ok) {
        statusLine.textContent = "Friends is unavailable right now.";
        return;
      }
      const d = await r.json();
      if (!d.enabled) {
        statusLine.textContent = "Friends is off by default (set FRIENDS_ENABLED=true to open the listener port).";
      }
      const friends = d.friends || [];
      if (!friends.length) {
        listWrap.appendChild(_fEl("p", "No friends connected yet.", "muted"));
        return;
      }
      for (const f of friends) {
        const b = _fEl("button", f.name + " (" + f.status + ")", "btn-small");
        b.type = "button";
        b.addEventListener("click", () => loadDetail(f.id));
        listWrap.appendChild(b);
      }
    }

    await loadList();
  }

  function mountFriendsView() {
    const main = document.querySelector("main") || document.body;
    if (!main || document.getElementById("view-friends")) return;
    const sec = document.createElement("section");
    sec.id = "view-friends";
    sec.className = "view";
    sec.hidden = true;
    main.appendChild(sec);
    renderFriendsView(sec);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountFriendsView);
  } else {
    mountFriendsView();
  }
})();
