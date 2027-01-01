## Approval cards show what a command runs beside a hidden secret (2027-01-01)

**Security** · On an approval card, a hidden secret in a command or code covers the secret alone.

The quote, bracket or separator after a secret stays on the card: `export API_KEY=…; python x.py` shows the `;`. A value read by name, such as `os.getenv("OPENAI_API_KEY")`, is shown as it is.
