## Approval cards show what a command runs beside a hidden secret (2027-01-01)

**Security** · On an approval card, a hidden secret in a command or code covers the secret alone, and a card that hides more than that can only be denied.

The quote, bracket or separator after a secret stays on the card: `export API_KEY=…; python x.py` shows the `;`. A value read by name, such as `os.getenv("OPENAI_API_KEY")`, is shown as it is, and an environment given to a command (`env`) shows its names and the values that are no secret. Approve stays where the hidden part is surely one plain value: a single word after `=`, in a header, in a JSON member or in an address. Anywhere else, in every argument of a tool that runs something or comes from an MCP server, the card says so in English and Arabic and offers Deny alone, in the web UI, chat apps and the terminal; a worker's call is refused.
