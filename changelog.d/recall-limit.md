## One time limit for memory search (2027-01-02)

**Memory** · Kazma uses the matches it has ranked when time runs out and says the search was incomplete.

If several requests to the embedding service fail together, Kazma waits 30 seconds before trying again. Each failed retry doubles the wait up to ten minutes.
