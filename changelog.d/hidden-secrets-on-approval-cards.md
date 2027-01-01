## Approval cards show what a command runs beside a hidden secret (2027-01-01)

**Security** · On an approval card, a hidden secret in a command or code covers the secret alone, and a card that hides more than that can only be denied.

The quote, bracket or separator after a secret stays on the card: `export API_KEY=…; python x.py` shows the `;`. A value read by name, such as `os.getenv("OPENAI_API_KEY")`, is shown as it is, and an environment (`env`) or a request's headers show their names and the values that are surely no secret. Approve stays where the hidden part looks like a key or a password: one word with letters and digits, or of 16 characters or more, after a name such as `API_KEY=`, in a header, in a JSON member or in an address. Anywhere else, in every argument of a tool that runs something or comes from an MCP server, the card says so in English and Arabic and offers Deny alone, in the web UI, chat apps and the terminal; a worker's call is refused.
