## Python snippets run once when Docker loses the result (2027-01-02)

**Chat** · If Docker loses the result of approved code, Kazma warns you to check before trying again.

Automatic mode runs code on the host only when policy allows it and Docker could not start the code. Kazma checks again for a missing Docker command after 60 seconds.
