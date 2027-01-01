## Approval cards show what a command runs beside a hidden secret (2027-01-01)

**Security** · On an approval card, a hidden secret in a command or code covers the secret alone, and a card that hides more than that can only be denied.

The quote, bracket or separator after a secret stays on the card: `export API_KEY=…; python x.py` shows the `;`. A value read by name, such as `os.getenv("OPENAI_API_KEY")`, is shown as it is, and an environment given to a command (`env`) shows its names. Where more than the secret itself would be hidden, the card says so in English and Arabic and offers Deny alone, in the web UI, chat apps and the terminal; a worker's call is refused.
