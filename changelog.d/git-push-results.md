## Git pushes respect push addresses and report lost replies (2026-12-27)

**Developer** · Git pushes distinguish a refused upload from a lost reply and no longer rebase or push again because of hook text.

A push sends one branch even when the remote is a mirror. A configured forced refspec cannot overwrite the remote branch. If the remote's settings send the branch to another name, as review servers do, the tool stops before pushing. If an on-demand submodule push fails, the answer points to `push.recurseSubmodules` and explains what to check.

Pulls follow the current branch even without origin. If a named alternative conflicts with the branch's upstream, the tool stops before fetching.
