# Mail

| What it can do when he asks | Asks first? | Good to know |
|---|---|---|
| Search by words, sender, recipient, date, or read or unread | No | |
| Read a message or a whole conversation | No | An unread message stays unread. |
| Summarize mail | No | Reads at most the newest 50 messages for one summary, and says where it stopped. |
| List a message’s attachments, or save one to the laptop | No, except for some older kinds of file | See “Attachments” below. |
| List his folders with their counts | No | |
| Mark read or unread, flag, set categories or importance | No | Three messages per request. A due date on a flag needs a start date. |
| Move a message between Focused and Other, the two tabs of his inbox | No | Three messages per request. Later mail from that sender is not affected. |
| Move a message to a folder he already has, or archive it | No | One message per request. |
| Write or change a draft, including a reply, a reply to all or a forward | No | The draft waits in the Prepared view of the secretary’s window, not in Outlook’s Drafts. Nothing is sent. |
| Send, reply, reply to all or forward | **Yes** | A forward carries the original’s attachments. A draft with a blank still to fill in cannot be sent. |
| Delete a message, or a draft in Outlook’s Drafts | **Yes** | One message per request. It goes to Deleted Items, where he can get it back in Outlook. A draft the secretary wrote, in the Prepared view, cannot be deleted in version 0.1. |
| Create, change, reorder, turn off or delete an inbox rule | **Yes** | Once approved, a rule keeps working on its own. It acts on new mail only. A rule can forward mail. One that forwards outside the company (to an address at another domain) always asks, and the company may block the forwarding. |
| Block a sender, or everyone at a domain (the part of an address after the @) | **Yes** | Their new mail goes to Junk Email. To unblock someone, he uses Outlook’s junk email settings. |
| Always send one person’s mail to Focused or to Other, or stop doing so | **Yes** | |
| Delete a category | **Yes** | A category cannot be renamed. |
| Tell him what his automatic reply is set to | No | |
| Turn the automatic reply on or off, schedule it or change its text | **Yes** | See “Automatic replies” below. |

If a message is missing from the inbox, the secretary may have moved it: see [automatic-work.md](automatic-work.md), “What it does by itself”.

It cannot attach a file to a message or send a read receipt. He does both in Outlook. Every message it sends shows him as the sender. It cannot send as someone else or “on behalf of” him.

To move, archive or delete several messages, he makes one request for each or selects them together in Outlook.

## Attachments

This covers attachments on messages and on calendar events.

| Kind | What happens |
|---|---|
| Documents, pictures, and Outlook items such as an attached message, event or contact | Saved without asking |
| Older Office files (.doc, .xls, .ppt) and OpenDocument files, which can carry hidden programs | Saved only after he approves |
| Any other kind | Not saved. He opens the message or event in Outlook and saves it there. |
| A link to a file | The secretary gives him the link. |

Saved files go to a folder that he will not find by browsing: `%LOCALAPPDATA%\StevensAssistant\work`. If he asks where a file went, tell him to open File Explorer, paste that line into the address bar at the top and press Enter. Suggest that he copy the file to a folder of his own, and that he leave the rest of that folder alone, because the secretary works in it.

## Automatic replies

There can be one reply for people inside the company and another for people outside. He can have the outside reply go to everyone outside, only to his contacts, or to nobody.

## Example requests

- “Summarize the mail that came in this morning.”
- “Find the message from Dana with the invoice attached.”
- “Draft a reply to Dana saying Thursday works.”
- “Forward Mark’s last message to Dana.”
- “Move Mark’s last message to my Projects folder.”
- “Turn on my automatic reply from Friday to Monday, saying I’m back on Tuesday.”
