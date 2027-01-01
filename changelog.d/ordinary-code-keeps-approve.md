## Ordinary code keeps its Approve on an approval card (2027-01-01)

**Security** · An approval card shows a command or code where nothing secret is hidden in it, so an ordinary script can be read whole and approved.

Shown are a value that is a call (`password = getpass.getpass()`, `secrets.token_hex(32)`), a name read from the environment (`os.getenv("KEY")`), the line after `if not password:`, and the parameters that follow a hidden one in an address. A word in quotes that could be the secret stays hidden: `load_key("abc123")` can only be denied. A card that waited through an update is judged when it is answered, and a swarm worker's card for a saved X draft shows the draft's words or can only be denied.
