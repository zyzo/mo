---
name: daily-brief
description: How to write the user's daily brief from their calendar, inbox and notes. Use when the user asks for a brief or summary of their day, or when a scheduled run asks for one.
---

# Daily brief

1. Calendar: use your calendar tool to list events from now to the end of today (through tomorrow if it is after 18:00).
2. Mail: use your mail tool to find unread inbox messages from the last day, then keep only what needs the user (see the inbox-triage skill).
3. If you have no calendar or mail tool, say so in one line and continue with what you have.
4. Notes: look in /notes/ for a daily note for today or an open task list, if the vault has one. Skip this step silently if it does not.
5. Write the brief in this order, leaving out any empty section:
   - **Today**: events in time order, one line each (time, title, place).
   - **Needs you**: mail waiting on the user, one line each (who, what, by when).
   - **Open**: at most three unfinished items from notes.
6. Keep it under 150 words. No greeting and no sign-off.
7. In a scheduled run, deliver it with `notify_user`. In a chat, just answer.
