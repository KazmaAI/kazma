## Space moves preserve text and legacy facts keep their space (2026-12-30)

**Spaces** · Moving a space now changes identities only in the fields that record them.

Code, messages and file names beginning with `member_` keep their wording.
Legacy memory conversion keeps each tenant's facts separate and lists rows
with unclear ownership for correction in the source files. Tables from
before tenant IDs existed still go to the owner's space.
