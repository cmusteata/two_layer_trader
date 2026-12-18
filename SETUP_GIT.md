# One-time GitHub setup (PowerShell)

Done on 2026-11-09 (r58). The repository is https://github.com/cmusteata/two_layer_trader (public since 2026-12-17).
Kept for reference only, e.g. to set the project up on a new computer: then just
`git clone https://github.com/cmusteata/two_layer_trader.git` and follow README.md "First-time setup".

Original steps:

1. Install Git: https://git-scm.com/download/win (defaults are fine). Open a NEW PowerShell window.
2. On github.com: New repository -> name `two_layer_trader` -> **Private** (made public on 2026-12-17) -> do NOT add README/.gitignore -> Create.
3. Unzip `trader_git_setup.zip` into the project folder, then:

```powershell
cd C:\Users\muste\robin\two_layer_trader
git init
git config user.name "Your Name"
git config user.email "you@example.com"
git add .
git status                      # check: NO config.yaml, data/, .robinhood_*.json, .venv in the list
git commit -m "r58: initial import"
git tag r58
git branch -M main
git remote add origin https://github.com/<your-username>/two_layer_trader.git
git push -u origin main
git push origin r58               # tags are lightweight: --follow-tags would skip them
```

The first push opens a browser window to sign in to GitHub.

4. From then on, start Claude Code in the folder (`claude`) and ask for changes; it follows CLAUDE.md.
