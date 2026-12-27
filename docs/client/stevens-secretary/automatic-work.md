# Work it does without being asked, and settings

## What it does by itself

It works by itself only while the laptop is on and awake and he is signed in to Windows. The secretary’s window can be closed. It looks for new mail about every two minutes. None of this work sends a message or an invitation to anyone.

| Work | What happens |
|---|---|
| Sorting new mail | Marks each new message with a category: “Action” when it needs his reply or something else from him, or “FYI” when it is for his information only. |
| Clearing the inbox | Moves marketing (company newsletters included), sales pitches and automatic notices to a folder named “Marketing and notifications”. Anything that could be important stays where it is. |
| Finding mail that asks to meet | This is mail in which someone asks for a meeting, not a calendar invitation. Lists each one in the Prepared view, with any conflicts, a time when he is free and a draft answer. Nothing is booked or answered until he asks, for example “Book the meeting Dana asked for.” |
| Keeping its record | Notes what arrives and changes, for lookups. |
| Tagging people | Only if he has asked for a kind of tag, such as “personal” for certain addresses. The tag is in the secretary, not in Outlook. |
| Putting categories on events | Only if he has set it up, by words in the event’s title, such as “Put the category Board on every event with ‘board’ in its title.” |

It judges mail with AI, so it can sort a message wrongly. If something seems to be missing, he should look in “Marketing and notifications”.

## When it sends a Windows notification

It sends one only when:

- a person he has named for alerts writes to him. Nobody is named until he asks, and an alert comes only if the secretary can confirm that the message is really from that person;
- one sender sends more than 20 messages within an hour. The secretary then stops sorting that sender’s extra messages with AI until he asks about them, and notifies him at most once a day about the same sender;
- Claude’s usage limit is reached, or his Claude account is on hold;
- Microsoft needs him to sign in again;
- a piece of its automatic work left something for him to deal with. In version 0.1, some of these bring no notification.

Clicking a notification opens the window.

## Changing what it does

To change a setting, **he asks in plain words** in the secretary’s window. The Settings view shows how each kind of work is set, but he cannot change it by clicking there in version 0.1.

- This covers both the work it does by itself and the things he asks for, such as sending mail.
- Each kind of work is set to one of three levels: done without asking, asks him first, or not done. Four kinds cannot be set to “asks him first” in version 0.1: sorting new mail, moving marketing mail, tagging people, and putting categories on events by words in the title. He can have those done without asking, or not done. Keeping its record cannot be changed in version 0.1: it notes the people who write to him whatever he asks.
- It works by itself only on the kinds of work in the table above, and sends only the notifications listed below. It refuses a setting that would have it start any other work by itself or on a schedule. For always moving one sender’s mail, or any mail, it offers an Outlook inbox rule that moves it instead. For anything else, he asks each time.
- If a change would let the secretary do something without asking that needs approval now, it shows a special prompt, and he must confirm it.
- He can have it send to people he names without asking each time. He names each address or company domain, and confirms the special prompt.
- Three things always ask, whatever the settings: sharing his calendar or giving someone more access, forwarding mail outside the company, and sending to anyone the setting does not name.
- A change can cover a whole kind of work, or only the senders or addresses he names. After a change, he can check in the Settings view that it says what he meant.

## Example requests

- “Stop moving marketing mail out of my inbox.”
- “Leave mail from news@example.com in my inbox.”
- “Alert me when Dana writes.”
- “Send my emails to Mark without asking me first.”
- “Use the word ‘approved’ instead of ‘confirmed’.”
