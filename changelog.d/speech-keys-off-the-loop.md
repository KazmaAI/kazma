## Speech services no longer hold up Kazma while they read their key (2026-12-27)

**Chat** · Speaking to Kazma and hearing its answers no longer makes other chats and pages wait while the speech service's saved key is read.

This affected OpenAI, Groq, Cohere and NVIDIA when the key was not handed over by the caller or set as an environment variable. While the settings answered slowly, everything else stood still.
