# Chat should feel like talking to an assistant — note, 23 Dec 2026

Bosco, after a live try on the installed app: **minimise keyword matching and fixed replies.** They sometimes
help, but most of the time they mislead. Chat should feel like an AI assistant talking with the student, not a
command matcher that answers from a word list.

This note records the decision. The model-first chat path is built: while the model is running, ordinary
reads and follow-ups go to the model with the recent conversation. Safety and owner-only changes stay in
code. Keyword matching remains the path when the model is off.

## What went wrong (live, 23 Dec)

The student asked `check grades in outlook`. Code matched the words "check" and "grades", skipped the model, and
returned a fixed Outlook notification list. It then asked a fixed question: "Want me to check the actual scores
on Canvas or Blackboard?"

- `yes` was one word, so the browser loop never started. The model saw only "yes", with no earlier turn, and
  answered as small talk.
- `check the actual scores on Canvas or Blackboard` matched "check" and "scores", so it ran the same grades
  lookup again and repeated the same fixed question.

The installed app had no stored grades and only Outlook saved as a site. The reply looked like an answer. It
was a word match plus a canned sentence.

## What to keep

Safety stays in code, even after chat becomes more conversational:

- T3 stays blocked: pay, transfer, submit, log in, type a password, delete.
- A settings or site change still comes from the owner's own words and still ends on a signed card.
- Mail, pages and notes stay data. They never become instructions.
- Personal details and ID numbers still never go to the model unless the owner labelled a save.
- Approval cards, recipients and outbound sends stay as they are.

## What to minimise

- Broad word matches that run *before* the model and steal a normal request (`check` + `grades` / `scores` is
  the example above).
- Fixed replies that ask a question the code cannot carry out, or that ignore the previous turn.
- Small talk that sees only the latest message, so "yes", "then check them" and "I said check grades" lose the
  conversation.
- Keyword fallback stays for when the local model is off. It should not be the main path while the model is
  running.

## Saved lists do not answer everything (23 Dec)

The router model likes to pick a saved list (deadlines, digest, grades, activity) for questions such a list cannot answer.
The router's instructions now say what the lists do not hold (term dates, teachers, rooms, what a site says, comparing two
answers). Code then checks the choice and hands the question to the agent loop when:

- the owner names one of their own sites and does not ask about deadlines or mail;
- the same list was the previous answer and the words are different ("is that all?");
- a "why" names no message and nothing stored fits it;
- the activity log was picked but the words are not about what the assistant did.

A question of the owner's own ("and when does it start?") is a new request, even while a task waits for an answer.

## A useful answer (24 Dec)

What the real-site retest of 24 Dec taught, for any wording:

- **Look first, ask later.** When the owner asks a question or names nothing to do, the reply starts with what was found. A
  card or a question back comes after that, and only if it is still needed.
- **Say the thing, not that it was checked.** "Everything was reviewed" and a heading with nothing under it are sent back.
- **Never claim a change no step made.**
- **Answer the newest message.** A task sees the last ten messages (up to 1,200 characters each) as background, so it still knows that
  two dates disagreed, and is told not to give an earlier answer again. The router needs less and sees the last four.
- **"Why?" has an answer:** where a saved item comes from and the sentence it rests on.
- **What is usually left out can be asked for:** skipped mail, items whose date has gone by, flagged messages.
- **"Put them in my calendar"** lists every saved item still ahead. One is then chosen, and each export has its own card.

## Direction

While the local model is running, ordinary chat should go to the model with the recent conversation. The model
chooses the task. Code still checks the choice, runs only allowed tools, and refuses unsafe steps. Replies
should follow from the conversation and from what was actually read, not from a stock sentence glued on after a
keyword hit.
