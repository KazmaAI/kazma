## Say who did not get a mail sent by a mail server (2026-12-25)

**Chat** · When a mail server takes a mail for some people and refuses others, Kazma names those who did not get it.

It said "Sent successfully" for all of them. A mail the server took before breaking off is reported as sent, not as an error that invites a second one, and a server slow to take a mail no longer stops the rest of Kazma. A server that broke off before it had the mail sent nothing, and Kazma says so; one whose answer to a whole mail is unclear may have it, so the mail is not sent again. IMAP and POP accounts share one copy of the sending code. New tests hold a whole conversation with a mail server on the test's own machine, over checked TLS.
