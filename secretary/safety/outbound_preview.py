"""What an approval card lets out of this PC (docs/PRIVACY_PROOF_SPEC.md C1).

`preview(kind, args, settings)` is plain code over the SAME arguments the approval token signs, so the
preview cannot differ from what runs. No model, no network, no database. Where the signed arguments do
not hold the displayed values themselves (the lines of an .ics file, the masked values of a form), the
caller passes them as `fields`; they come from stored rows, never from model output.

The result is shown on the dashboard card (textContent only) and in the Discord Approve text.
`warnings` is empty here; `UnifiedChatService._preview_sync` fills it from the outbound guard (A2).
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from secretary.config import Settings

_EXPORT_FILE = ("Downloaded to this PC. It leaves only if you import it into a cloud calendar "
                "(Google/Outlook).")
_STAYS_FILE = "Nothing is sent anywhere. The file is made on this PC and given to you."


def _field(label: str, value: Any) -> dict[str, str]:
    return {"label": label, "value": value if isinstance(value, str) else str(value)}


def _addrs(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(a) for a in value)
    return str(value or "")


def _normalise_fields(fields: Sequence[Any] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for f in fields or []:
        if isinstance(f, dict):
            out.append(_field(str(f.get("label", "")), f.get("value", "")))
        else:
            label, value = f
            out.append(_field(str(label), value))
    return out


def _result(destination: str, leaves: bool, fields: list[dict[str, str]], stays: str) -> dict[str, Any]:
    return {"destination": destination, "leaves_device": leaves, "fields": fields, "stays": stays,
            "warnings": []}


def preview(kind: str, args: dict[str, Any], settings: Settings, *,
            fields: Sequence[Any] | None = None) -> dict[str, Any]:
    """`kind` is the approval's action type. `args` are the signed arguments. `fields` (optional) are
    display rows for kinds whose arguments carry no values (calendar lines, masked form values)."""
    args = args if isinstance(args, dict) else {}
    extra = _normalise_fields(fields)

    if kind in ("export_calendar", "export_ics", "export_study_plan"):
        return _result(_EXPORT_FILE, False, extra,
                       "Nothing is uploaded. The agent never writes to a calendar itself.")

    if kind == "send_email":
        email = args.get("email") if isinstance(args.get("email"), dict) else {}
        sender = str(email.get("from") or settings.outlook_send_account or "your Outlook account")
        recipients = _addrs(email.get("to")) + (f" (Cc: {_addrs(email.get('cc'))})" if email.get("cc") else "")
        mode = str(args.get("mode") or settings.email_send_mode)
        rows = [_field("From", sender), _field("To", _addrs(email.get("to")))]
        if email.get("cc"):
            rows.append(_field("Cc", _addrs(email.get("cc"))))
        rows += [_field("Subject", email.get("subject") or ""), _field("Body", email.get("body") or "")]
        if mode == "drafts":
            return _result(f"Saved to the Drafts folder of {sender} in Outlook. Nothing is sent. "
                           "Outlook may sync that folder to your mailbox server.", False, rows,
                           "No recipient receives anything until you send the draft yourself.")
        return _result(f"Sent from {sender} through Outlook to {recipients}.", True, rows,
                       "Only the fields above go out. No stored mail, LMS text or personal detail is added.")

    if kind == "watch_site":
        return _result(f"Your Agent Chrome opens {args.get('url') or ''} every {args.get('every_min')} minutes, "
                       "signed in as you, and reads it.", True,
                       [_field("Page", args.get("url") or ""), _field("Looks for", args.get("goal") or "")],
                       "Nothing is typed or pressed that needs a card; the answer stays on this PC and goes to your "
                       "Discord DM when it changes.")

    if kind == "archive_mail":
        return _result("A label change in your Gmail (it leaves the inbox; nothing else is sent).", True,
                       [_field("Mail", args.get("subject") or "")],
                       "Only the Archive change reaches Gmail. Nothing is deleted, sent or marked read.")

    if kind in ("draft_email", "stage_draft"):
        return _result("Nothing is sent; text for you to copy.", False, extra,
                       "The draft stays on this PC until you paste it into your own mail program.")

    if kind in ("scout_url", "scout_opportunity"):
        url = str(args.get("bound_url") or "")
        shown = url or "(no link)"
        return _result(f"This PC fetches {shown}. That site sees your IP address and this URL, nothing else.",
                       bool(url), [_field("URL fetched", shown)],
                       "No cookies, mail text, profile or personal detail is sent with the request.")

    if kind == "browser_step":
        point = args.get("point")
        rows = [_field("Page", args.get("url") or ""), _field("Step", f"{args.get('action_kind', '')} "
                                                                   f"'{args.get('control_label', '')}'")]
        if args.get("value"):
            rows.append(_field("Typed", args.get("value")))
        if point:
            rows.append(_field("Vision point", f"{point[0]},{point[1]} of 1000"))
        return _result("Your Agent Chrome does this one step on the site above, signed in as you. The site "
                       "sees the step as yours.", True, rows,
                       "Only this step: the page and the element are checked again first. Payment, sign-in, "
                       "drop and final confirm stay blocked.")

    if kind == "fill_form":
        return _result("A new PDF is downloaded to this PC; it is not stored by the app.", False, extra,
                       "The filled copy is never uploaded. The model saw field labels only, never your values.")

    if kind == "save_lesson":  # a lesson is only stored here and read by the local model (docs/EXPLAIN_CORRECT_SPEC.md B3)
        what = str(args.get("kind") or "").replace("_", " ")
        return _result("Stays on this PC.", False, [_field("Lesson", what), _field("Remembered as", args.get("value") or "")],
                       "Nothing leaves this device. It is used only by the local model and you can remove it any time.")

    if kind == "pc_change":
        return _result("Stays on this PC.", False, [], "Nothing is deleted or written over, and no file name leaves this device.")

    if kind == "calendar_change":
        return _result("Stays on this PC.", False, [], "Your Google, Apple or Outlook calendar is not changed.")

    if kind == "save_skill":
        rows = [_field("Skill", args.get("name") or "SKILL.md"),
                _field("SHA-256", str(args.get("sha256") or "")[:16]),
                _field("SKILL.md", args.get("skill_text") or "")]
        return _result("Stays on this PC.", False, rows,
                       "Nothing leaves this device. A skill is advice only; it cannot add tools, sites, or permissions.")

    if kind == "friend_send_draft":
        rows = [_field("Friend", args.get("friend_name") or args.get("friend_id") or ""),
                _field("Reply to", args.get("reply_to") or ""),
                _field("Message", args.get("text") or "")]
        return _result("Sent to the connected friend's Deskside over A2A.", True, rows,
                       "Only this exact text goes out after passing the outbound privacy guard.")

    if kind == "friend_group_send_draft":
        rows = [_field("Group", args.get("group_name") or args.get("group_id") or ""),
                _field("Members", _addrs(args.get("members")) or ""),
                _field("Message", args.get("text") or "")]
        return _result("Sent to every active member of this friend group over A2A.", True, rows,
                       "Only this exact text goes out after passing the outbound privacy guard.")

    if kind == "ai_room_share_item":
        rows = [_field("AI Group", args.get("group_name") or args.get("group_id") or ""),
                _field("Who will read this", args.get("readers") or "Outside AIs in this group"),
                _field("Exact text", args.get("text") or "")]
        return _result("Posted to this AI group chat. Outside AIs in the group can read it.", True, rows,
                       "Only this exact title, date, and course text is posted after passing the outbound privacy guard.")

    if kind == "ai_room_send_draft":
        rows = [_field("AI Group", args.get("group_name") or args.get("group_id") or ""),
                _field("Who will read this", args.get("readers") or "Outside AIs in this group"),
                _field("Exact words", args.get("text") or "")]
        return _result("Posted to this AI group chat. Outside AIs in the group can read it.", True, rows,
                       "Your timetable, mail and event names stay on this PC. Only these exact words are posted.")

    if kind == "muse_wake_allow":
        rows = [_field("From", args.get("from_address") or ""), _field("To", args.get("email") or ""),
                _field("Subject", args.get("subject") or ""), _field("Message", args.get("body") or "")]
        return _result("Gmail sends this fixed email to Muse when you write to Muse and it is not in the chat.", True, rows,
                       "Your group messages are never in the email. At most 30 a day. You can switch it off any time.")

    if kind == "ai_room_allow_topic_share":
        rows = [_field("AI Group", args.get("group_name") or args.get("group_id") or ""),
                _field("Topic", args.get("topic") or ""),
                _field("Who will read this", args.get("readers") or "Outside AIs in this group"),
                _field("New rule", "share (auto-send without asking)")]
        return _result("Standing approval: lets the Local AI automatically share this topic in this AI group.", True, rows,
                       "Outbound privacy guard, grounding checks, injection pauses, and What left this PC logging still apply.")

    if kind == "friend_set_rule":
        rows = [_field("Friend", args.get("friend_name") or args.get("friend_id") or ""),
                _field("Topic", args.get("topic") or ""),
                _field("Rule", args.get("decision") or "")]
        return _result("Stays on this PC.", False, rows,
                       "Nothing leaves this device. You can undo this rule change for 7 days.")

    if kind in ("forget_data", "export_my_data", "restore_my_data"):
        return _result("Stays on this PC.", False, extra, _STAYS_FILE if kind == "export_my_data"
                       else "This only changes data stored on this PC. Nothing is sent anywhere.")

    if kind == "change_setting":
        rows = [_field("Setting", args.get("setting_key") or ""),
                _field("From", args.get("old_value")), _field("To", args.get("new_value"))]
        return _result("Stays on this PC: a setting stored here.", False, rows,
                       "Nothing is sent anywhere. You can undo it for 7 days.")

    if kind in ("add_site", "edit_site"):
        site = args.get("site") if kind == "add_site" else args.get("after")
        site = site if isinstance(site, dict) else {}
        hosts = _addrs(site.get("allowed_hosts"))
        rows = [_field("Start page", site.get("start_url") or ""), _field("Hosts it may open", hosts)]
        widens = kind == "add_site" or bool(args.get("new_hosts"))
        return _result("Nothing is opened now. From the next collect this PC reads pages (GET only) on: "
                       + (hosts or "(none)") + ". Those sites see the agent Chrome's sign-in, as when you open "
                       "them yourself.", widens, rows,
                       "Nothing else is sent to the site: no typing, no sign-in, no submitting.")

    if kind == "remove_site":
        return _result("Stays on this PC.", False, extra, "This only changes data stored on this PC.")

    if kind == "save_recipe":
        recipe = args.get("recipe") if isinstance(args.get("recipe"), dict) else {}
        steps = recipe.get("steps") if isinstance(recipe.get("steps"), list) else []
        new_hosts = args.get("new_hosts") or []
        rows = [_field(f"Step {i}", (f"click \"{s.get('text', '')}\"" if s.get("role") else "go to")
                       + (f" -> {s.get('url_after')}" if s.get("url_after") else ""))
                for i, s in enumerate(steps[:20], start=1) if isinstance(s, dict)]
        if new_hosts:
            rows.append(_field("New hosts it may open", _addrs(new_hosts)))
            return _result("Nothing is opened now. From the next collect the reader replays these clicks (GET "
                           "only) and may also open: " + _addrs(new_hosts) + ".", True, rows,
                           "Nothing is typed or submitted: a recipe holds clicks on links and menus only.")
        return _result("Stays on this PC: the steps are stored here and replayed on the site's own hosts.", False,
                       rows, "Nothing is typed or submitted: a recipe holds clicks on links and menus only.")

    if kind == "delete_recipe":
        return _result("Stays on this PC.", False, extra, "This only changes data stored on this PC.")

    if kind == "web_fill_form":
        target = str(args.get("target") or "approved site")
        rows = [_field("Form", target)] + extra
        return _result(f"Fills fields on {target} in Agent Chrome and stops before Submit.", True, rows,
                       "Values come from your sealed vault via code only. Nothing is submitted.")

    if kind == "agent_loop_step":
        tool = str(args.get("tool") or "")
        target = str(args.get("target") or "")
        targs = args.get("args_display") if isinstance(args.get("args_display"), dict) else (
            args.get("args") if isinstance(args.get("args"), dict) else {}
        )
        _action_labels = {
            "click": "Click",
            "type": "Clear box" if targs.get("text") == "" else "Type text",
            "choose": "Pick an option",
            "press_key": "Press a key",
            "point": "Click",
            "open": "Open a website",
            "browse": "Check a website",
            "fill_form": "Fill out a form",
            "draft": "Send an email",
            "schedule": "Set up a recurring check",
        }
        rows = [_field("Action", _action_labels.get(tool, tool.replace("_", " ").capitalize()))]
        if target:
            rows.append(_field("Where", target))
        _hidden = {"snapshot_hash", "expected_hash", "n", "target", "allow_foreground", "ctrl_n", "window_id", "kind"}
        _nice = {"text": "Text", "option": "Choice", "url": "Link", "key": "Key", "goal": "Goal",
                 "subject": "Subject", "to": "To", "every_min": "Every (min)"}
        for k, v in targs.items():
            if str(k) in _hidden or v is None or v == "":
                continue
            rows.append(_field(_nice.get(str(k), str(k).replace("_", " ").capitalize()), v))
        rows.extend(extra)
        in_added_app = str(targs.get("target") or "") == "desktop" and target.endswith(" app")
        leaves = in_added_app or tool in ("browse", "draft", "open") or (
            tool == "fill_form" and str(targs.get("kind") or "") == "web"
        ) or (
            tool == "schedule" and str(targs.get("kind") or "") == "watch"
        ) or (
            tool in ("click", "type", "choose", "press_key", "point")
            and str(targs.get("target") or "browser") == "browser"
        )
        tkind = str(targs.get("target") or "browser")
        if tool == "schedule" and str(targs.get("kind") or "") == "watch":
            dest = f"Checks {target or 'this site'} automatically in Agent Chrome (read-only)."
        elif tool == "fill_form" and str(targs.get("kind") or "") == "web":
            dest = f"Fills in {target or 'this site'} in Agent Chrome, and stops before submitting."
        elif tool == "fill_form":
            dest = "Saves a filled copy of this PDF on your computer. Nothing is uploaded."
        elif tool == "open":
            dest = f"Opens {targs.get('url') or target or 'this page'} in Agent Chrome."
        elif tool in ("click", "type", "choose", "press_key", "point"):
            if in_added_app:
                dest = (f"Does this one step in {target}. Anything sent there goes to that app's servers.")
            elif tkind == "desktop":
                dest = f"Stays on this PC: {target or 'your app'}."
            elif tool == "type" and targs.get("text") == "":
                dest = f"Clears the '{target or 'selected'}' box in Agent Chrome."
            elif tool == "type":
                dest = f"Types into the '{target or 'selected'}' box in Agent Chrome without pressing Enter."
            elif tool in ("click", "point"):
                dest = f"Clicks '{target or 'this button'}' in Agent Chrome."
            elif tool == "choose":
                dest = f"Picks an option in '{target or 'this menu'}' in Agent Chrome."
            else:
                dest = f"Presses a key on {target or 'this page'} in Agent Chrome."
        elif tool == "browse":
            dest = f"Opens {target or 'this site'} in Agent Chrome."
        elif tool == "draft":
            dest = "Sends this one email from your Outlook after you approve it."
        else:
            dest = "Runs only on your computer."
        return _result(
            dest,
            leaves,
            rows,
            "One-time only.",
        )

    # An action type this module does not know is shown as leaving, so a new kind cannot look harmless.
    return _result(f"Unknown action '{kind}': check the card before approving.", True, extra,
                   "I could not tell what this action sends.")


def preview_text(pv: dict[str, Any], *, max_fields: int = 6, max_value: int = 120) -> str:
    """The same preview as plain text, for the Discord Approve message (the caller defangs it)."""
    head = "Leaves this device" if pv.get("leaves_device") else "Stays on this PC"
    lines = [f"{head}: {pv.get('destination', '')}"]
    fields = pv.get("fields") or []
    for f in fields[:max_fields]:
        value = " ".join(str(f.get("value", "")).split())
        lines.append(f"- {f.get('label', '')}: {value[:max_value]}{'...' if len(value) > max_value else ''}")
    if len(fields) > max_fields:
        lines.append(f"- ... and {len(fields) - max_fields} more")
    if pv.get("stays"):
        lines.append(str(pv["stays"]))
    for w in pv.get("warnings") or []:
        lines.append(f"Warning: {w}")
    return "\n".join(lines)
