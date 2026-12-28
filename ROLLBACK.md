# Rollback

1. In the clone, on a branch `build/rollback-rNN` from dev: `git restore --source=rNN --staged --worktree trader RULES.md`, and a
   line in CHANGELOG.md and HANDOFF.md. The commit message goes into `../reports/rollback-rNN/message.txt`. `git add -A`, no
   commit. The user approves every protected file that changed. From r174 on restore also the agents' files, `*/RULES.md`, from the same version.
   For r173 and older they stay as they are, those versions don't have them.
2. `../../two_layer_trader/.venv/Scripts/python.exe tools/release.py dev`. The self-tests must pass. rNN
   was released before, so gate and audit are needed only if the script says so: when other files than trader/, RULES.md and text change.
3. The user runs the same with `main` in a terminal window, in the clone's folder, types the yes, and the script restarts the trader itself as its last step, if
   trader/ changed.
