## Chat uploads and document records follow their retention periods (2027-01-02)

**Documents** · Kazma removes unused chat exports after an hour and clears expired document records during maintenance.

An import keeps its file until it finishes. Cleanup removes deleted documents after their retention period. It also removes replaced versions once all their jobs have failed or been cancelled and the waiting periods have passed. You can still retry a failed current version. A dry run counts the documents and jobs that would be removed.
