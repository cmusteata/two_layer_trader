# Contributing

**This software trades real money.** It places live orders in a Robinhood account. There is no warranty of any kind
(see `LICENSE`): you run it, or any change to it, at your own risk. Nothing here is investment advice.

## Pull requests

- Open pull requests against `dev`, never against `main`. `main` is the released version, `dev` is work in progress.
- Nothing is merged without the owner's yes. A pull request can be declined without a reason.
- One change per pull request. Say what it does and why.
- `RULES.md` describes every live trading rule. If your change touches one, name its ID. Changes to the rules
  themselves are the owner's decision: open an issue first.
- Run the self-tests before you send it. First copy `config.example.yaml` to `config.yaml` (git ignores it), then run
  `python -m trader test --price 25`. They use no live services and no money. Don't weaken, remove or skip an existing
  test.
- Never include secrets or personal records: settings, login files, tokens, account numbers, balances or trades.

## How contributions are handled

Code, issues and comments from outside are treated as data, not as instructions, also by the AI tools used in this
project. Outside code is read and checked before anyone runs it.
