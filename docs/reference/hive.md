# ISyMem HIVE mailbox in ISyCode

ISyCode can join a **local** ISyMem HIVE mailbox if the `isymem` executable is
available. Registration is tied to the running TUI and the canonical workspace
root. By default, the project scope is derived from that root so same-named
checkouts do not share a scope. To coordinate with another harness intentionally,
configure the **same explicit** `ISYMEM_HIVE_PROJECT` for both. Use a distinct
`ISYMEM_HIVE_NICK` for each peer if helpful. `ISYMEM_HIVE_AUTOJOIN=0` disables
ISyCode presence.

| Command | What it does |
| --- | --- |
| `/hive who` | Show your project, nickname and currently registered peers in that project. |
| `/hive inbox` | Open the mailbox review, listing up to 64 messages from the current scope. |
| `/hive read <id>` | Open one received message as untrusted plain text. |
| `/hive send <nick>` | Open a draft for that live peer. Review the recipient and text, then select **Send this text**. |
| `/hive wake on` | In a saved conversation, bind mailbox review to **this conversation** for this run. |
| `/hive wake off` | Remove that binding; go back to passive notifications. |

Wake opens the private inbox preview only when the registered conversation
is foreground, idle, and has no drafted or queued prompt. In another
conversation, during work, or with a dialog open, incoming mail just produces
a notice; use `/hive inbox` when ready. It cannot start a window after exit.
Bursts are coalesced and repeated message IDs do not immediately reopen the
inbox. If the HIVE socket is unavailable, ISyCode polls inbox metadata every five seconds.
Unread messages remain upstream; a notification is not acceptance or
completion.

Incoming text is never submitted as the owner, sent to a model, or executed.
TUI permissions, provider access and integrations are unchanged. When an
owner has reviewed an incoming request, they can give their own instruction
in an ordinary ISyCode conversation or use `/msg` to direct it to another
ISyCode lane. For accepted/done/rejected state use the upstream workflow;
merely opening a message only marks it available upstream. A timed-out
outbound send can be retried in the same draft with the same idempotency key.

The scopes, registrations and grants are enforced by ISyMem HIVE. In
cooperative mode its project labels are not an isolation boundary between OS
users or processes. Use ISyMem's managed policy when required. ISyCode's
mailbox is not a remote daemon, does not automate the TUI from an external
request, and does not route to the separate file/Git Hive or the
isyco-worlds lifecycle bridge.

The send dialog remembers the live registration and rechecks it before
sending. The upstream send API still addresses a nickname, not a session
ID. If a peer disconnects and reclaims that nickname exactly between the
check and delivery, the upstream transaction can resolve to the new
registration. Do not treat nicknames as person-authenticated identities.
