// Skills section under advanced settings (textContent only, guarded mutations).
(function () {
  function _skillsHeaders() {
    return { "Content-Type": "application/json", "X-Secretary-Request": "1" };
  }

  function _skillsEl(tag, text, cls) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  async function renderSkillsSection(container) {
    container.textContent = "";
    const head = _skillsEl("h3", "Skills");
    const sub = _skillsEl(
      "p",
      "Reusable SKILL.md steps saved on this PC. A skill is advice only and cannot change permissions, tools, or sites.",
      "muted"
    );
    const listWrap = _skillsEl("div", "", "skills-list");
    const viewer = _skillsEl("pre", "", "skill-viewer");
    viewer.style.display = "none";
    const editorWrap = _skillsEl("div", "", "skill-editor");
    editorWrap.style.display = "none";
    const statusLine = _skillsEl("p", "", "muted");

    container.appendChild(head);
    container.appendChild(sub);
    container.appendChild(listWrap);
    container.appendChild(viewer);
    container.appendChild(editorWrap);
    container.appendChild(statusLine);

    async function load() {
      listWrap.textContent = "";
      statusLine.textContent = "";
      let data;
      try {
        const res = await fetch("/api/skills");
        if (!res.ok) {
          statusLine.textContent = "Skills are unavailable right now.";
          return;
        }
        data = await res.json();
      } catch (_e) {
        statusLine.textContent = "Could not load skills.";
        return;
      }
      const skills = data.skills || [];
      if (!skills.length) {
        listWrap.appendChild(_skillsEl("p", 'No skills saved yet. Say "make a skill: ..." in Ask chat to create one.', "muted"));
        return;
      }
      for (const sk of skills) {
        const row = _skillsEl("div", "", "skill-row");
        const title = _skillsEl("strong", sk.name + " ");
        const desc = _skillsEl("span", sk.description || "", "muted");
        const info = _skillsEl("div", "");
        info.appendChild(title);
        info.appendChild(desc);

        const actions = _skillsEl("div", "", "skill-actions");

        const toggle = document.createElement("input");
        toggle.type = "checkbox";
        toggle.checked = !!sk.enabled;
        toggle.title = "Enable or disable skill";
        toggle.addEventListener("change", async () => {
          const r = await fetch("/api/skills/" + encodeURIComponent(sk.id) + "/toggle", {
            method: "POST",
            headers: _skillsHeaders(),
            body: JSON.stringify({ enabled: toggle.checked }),
          });
          if (!r.ok) {
            toggle.checked = !toggle.checked;
            statusLine.textContent = "Could not update skill.";
          }
        });

        const viewBtn = _skillsEl("button", "View", "btn-small");
        viewBtn.type = "button";
        viewBtn.addEventListener("click", () => {
          editorWrap.style.display = "none";
          viewer.textContent = sk.full_text || "";
          viewer.style.display = viewer.style.display === "none" ? "block" : "none";
        });

        const editBtn = _skillsEl("button", "Edit", "btn-small");
        editBtn.type = "button";
        editBtn.addEventListener("click", () => {
          viewer.style.display = "none";
          editorWrap.textContent = "";
          editorWrap.style.display = "block";
          const ta = document.createElement("textarea");
          ta.rows = 10;
          ta.style.width = "100%";
          ta.value = sk.full_text || "";
          const saveBtn = _skillsEl("button", "Review & Save skill", "btn-small");
          saveBtn.type = "button";
          const cancelBtn = _skillsEl("button", "Cancel", "btn-small");
          cancelBtn.type = "button";
          cancelBtn.addEventListener("click", () => {
            editorWrap.style.display = "none";
          });
          saveBtn.addEventListener("click", async () => {
            statusLine.textContent = "";
            const r = await fetch("/api/skills/" + encodeURIComponent(sk.id) + "/propose-edit", {
              method: "POST",
              headers: _skillsHeaders(),
              body: JSON.stringify({ skill_text: ta.value }),
            });
            const body = await r.json().catch(() => ({}));
            if (!r.ok) {
              statusLine.textContent = body.detail || "Could not prepare skill edit.";
              return;
            }
            const confirmBtn = _skillsEl("button", "Save skill", "btn-small");
            confirmBtn.type = "button";
            const previewBox = _skillsEl("pre", body.arguments ? body.arguments.skill_text : "", "skill-viewer");
            editorWrap.textContent = "";
            editorWrap.appendChild(_skillsEl("p", "Stays on this PC. Approve to save this SKILL.md:"));
            editorWrap.appendChild(previewBox);
            confirmBtn.addEventListener("click", async () => {
              const ar = await fetch("/api/ag-ui/approve", {
                method: "POST",
                headers: _skillsHeaders(),
                body: JSON.stringify({
                  token_id: body.token_id,
                  signature: body.signature,
                  acknowledge_diff: true,
                }),
              });
              if (!ar.ok) {
                statusLine.textContent = "Approval failed or expired.";
                return;
              }
              editorWrap.style.display = "none";
              await load();
            });
            editorWrap.appendChild(confirmBtn);
            editorWrap.appendChild(cancelBtn);
          });
          editorWrap.appendChild(ta);
          editorWrap.appendChild(saveBtn);
          editorWrap.appendChild(cancelBtn);
        });

        const dlLink = _skillsEl("a", "Download SKILL.md", "btn-small");
        dlLink.href = "/api/skills/" + encodeURIComponent(sk.id) + "/download";
        dlLink.download = (sk.name || "skill") + "-SKILL.md";

        const rmBtn = _skillsEl("button", "Remove", "btn-small");
        rmBtn.type = "button";
        rmBtn.addEventListener("click", async () => {
          const r = await fetch("/api/skills/" + encodeURIComponent(sk.id) + "/remove", {
            method: "POST",
            headers: _skillsHeaders(),
            body: "{}",
          });
          if (!r.ok) {
            statusLine.textContent = "Could not remove skill.";
            return;
          }
          await load();
        });

        actions.appendChild(toggle);
        actions.appendChild(viewBtn);
        actions.appendChild(editBtn);
        actions.appendChild(dlLink);
        actions.appendChild(rmBtn);
        row.appendChild(info);
        row.appendChild(actions);
        listWrap.appendChild(row);
      }
    }

    await load();
  }

  function mountSkillsSection() {
    const adv = document.querySelector("#advanced-settings, .advanced-settings, #view-settings");
    if (!adv || document.getElementById("skills-settings-section")) return;
    const sec = document.createElement("section");
    sec.id = "skills-settings-section";
    sec.className = "settings-section";
    adv.appendChild(sec);
    renderSkillsSection(sec);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountSkillsSection);
  } else {
    mountSkillsSection();
  }
})();
