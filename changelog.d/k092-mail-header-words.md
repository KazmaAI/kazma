## Arabic subjects and names in a mail keep their spaces (2026-12-25)

**Chat** · A long Arabic subject or name in a mail Kazma sends arrives with every space between its words.

Python before 3.13 dropped the space where it folded a long header, so two words arrived as one. The mails of Gmail, IMAP and POP accounts are read back in a test as the mail standard says, with each word of the subject first once.
