# Open Mic

Open Mic cleans up what you dictate in [Hex](https://github.com/anomalyco/hex) before it is pasted. It removes fillers and stutters, applies spoken edits like "cut that", turns counted items into lists, and fixes misheard words, grammar and punctuation.

Most dictations are cleaned in a few milliseconds by local rules. Only the ones that need judgment go to Claude Haiku, which takes about 1–2 seconds.

Open Mic is an add-on for Hex. It is not made by or affiliated with Hex or its authors.

## What it does

| You say | Open Mic pastes |
| --- | --- |
| um can you check the the logs please | Can you check the logs please? |
| the pricing page is confusing. cut that. the onboarding needs a new screen | The onboarding needs a new screen. |
| let's meet at three pm, actually no, make it four pm | Let's meet at 4 pm. |
| can you send it by friday question mark | Can you send it by Friday? |
| things to buy, one, milk, two, eggs, three, bread | Things to buy:<br>1. Milk<br>2. Eggs<br>3. Bread |

## How it works

1. Hex transcribes your speech and passes the text to the Open Mic transformation.
2. The local Open Mic service runs the rules in `src/cleanup_rules.py`. They handle hesitations, stutters, "cut that", "new line" and "new paragraph", spoken punctuation, times, simple corrections ("3 pm, actually 4 pm"), filler asides and clearly counted lists.
3. If the rules are not certain, the text goes to Claude Haiku instead. The service keeps a Claude process warm so this skips Claude's startup time. This covers, for example:
   - a word that isn't in the dictionary, often a misheard one,
   - a correction the rules can't apply,
   - a filler that might be a real word,
   - a list without a clear lead-in.
4. If the service is down, the transformation starts Claude directly. If Claude's answer is unusable, Hex pastes your words as transcribed.

The rules never guess. Anything ambiguous goes to Claude, and `tests/test_cleanup_rules.py` holds the ordinary sentences that must never be rewritten wrongly.

## Requirements

- macOS with Hex installed.
- [Claude Code](https://claude.com/claude-code), installed and signed in. Open Mic uses your own Claude login, and its Claude calls count toward your plan.
- `/usr/bin/python3`, which comes with the Xcode command line tools.

## Install

```bash
git clone https://github.com/kapilnchauhan77/open-mic.git
cd open-mic
./install.sh
```

Then open Hex, go to the Output pane and approve the Open Mic config. Hex asks once, because the config calls the local service and the `claude` command.

The installer:
- copies the files to `~/.config/hex`, saving a backup of any `hex.config.ts` you already have,
- creates a random local access token,
- starts the service with launchd so it runs at login,
- turns on the Open Mic transformation in Hex.

## Your own words

Words that are not in the macOS dictionary send a dictation to Claude, so it can fix them if they were misheard. To keep your names and jargon on the instant path, either:
- add them to Hex's vocabulary (`hex vocabulary add Kubernetes`), which Open Mic reads every 10 minutes, or
- add them to `~/.config/hex/known-words.txt`, one per line.

## Privacy

- Dictations the rules handle never leave your Mac.
- The others are sent to Anthropic through your Claude Code login.
- The service listens only on 127.0.0.1 and requires the local token.
- The service log records timings and which rule flagged a dictation, never the text.

## Tests

```bash
python3 -m unittest discover -s tests
```

## Uninstall

```bash
./uninstall.sh
```

This keeps your `known-words.txt` and any `hex.config.ts` backups.

## License

MIT. See [LICENSE](LICENSE).
