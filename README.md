# Open Mic

Open Mic cleans up what you dictate in [Hex](https://github.com/anomalyco/hex) before it is pasted. It removes fillers and stutters, applies spoken edits like "cut that", turns counted items into lists, and fixes many misheard words and punctuation.

Most dictations are cleaned in a few milliseconds by local rules. Only the ones that need judgment go to Claude Haiku, which usually takes about 1 second. If Claude can't answer, Codex does it, and if neither answers in time you get the text as the rules cleaned it.

Open Mic is an add-on for Hex. It is not made by or affiliated with Hex or its authors.

## What it does

| Hex hears | Open Mic pastes |
| --- | --- |
| Um, can you check the the logs please? | Can you check the logs please? |
| The pricing page is confusing. Cut that. The onboarding needs a new screen. | The onboarding needs a new screen. |
| Let's meet at three pm, actually no, make it four pm. | Let's meet at 4 pm. |
| Can you send it by Friday question mark | Can you send it by Friday? |
| Things to buy, one, milk, two, eggs, three, bread | Things to buy:<br>1. Milk<br>2. Eggs<br>3. Bread |

You can say "cut that", "scratch that", "strike that" or "forget that" to delete the sentence before it. If that was all you said, nothing is pasted. What you say after it stays, so a reason you give there is pasted too.

"Delete the last sentence" and "scratch the last line" work too, but a model has to decide whether you mean your own words, so they take about a second. If you mentioned a document, a message or some other text just before, Open Mic keeps the command and the sentence before it.

## Requirements

- macOS with [Hex](https://github.com/anomalyco/hex) installed and set up. Tested with Hex 3.9.0.
- [Claude Code](https://claude.com/claude-code), installed and signed in. Open Mic uses your own Claude login, and its calls count toward your plan.
- Optional: [Codex](https://github.com/openai/codex), installed and signed in with `codex login`. It cleans up while Claude can't. If you install it later, run `./install.sh` again. See [Privacy](#privacy) for what is sent and how to turn it off.
- `/usr/bin/python3`, which comes with the Xcode command line tools (`xcode-select --install`).

## Install

Hex must be open.

```bash
git clone https://github.com/kapilnchauhan77/open-mic.git
cd open-mic
./install.sh
```

Then open Hex, go to the Output pane and approve the Open Mic config. Until you do, Hex pastes your words uncleaned. Hex asks because the config calls the local service and can start the local rules. While Hex waits for your approval, Open Mic shows a notification, and again every hour.

To test it, dictate these two sentences:
- "Um, can you check the the logs please?" is cleaned by the local rules.
- "It was like really slow." is cleaned by a model, which removes the "like".

The installer:
- copies the files to `~/.config/hex`,
- creates a random local access token,
- starts a service with launchd, so it also runs after you log in again,
- turns on the Open Mic transformation in Hex's default mode, before any steps you already have.

It checks everything first. If the new service does not start, it puts your previous version back.

### If you have your own Hex config

Hex loads only one config file. The installer saves yours as `hex.config.ts.before-open-mic.<date>` and writes its own. If your config provides transformations that are turned on, the installer stops before it changes anything and explains how to keep them.

### Modes for single apps

A Hex mode has its own list of steps, so Open Mic does not run in your other modes until you turn it on there. The installer lists them.

## Update

```bash
cd open-mic
git pull && ./install.sh
```

If the Hex config changed, Hex asks you to approve it again. The update keeps the `claude` and `codex` it already uses. To change one, set `OPEN_MIC_CLAUDE` or `OPEN_MIC_CODEX` to its path once.

## How it works

1. Hex transcribes your speech and passes the text to the Open Mic transformation.
2. The local service runs the rules in `src/cleanup_rules.py`. They handle hesitations, stutters, "cut that", "new line" and "new paragraph", spoken punctuation, times, simple corrections ("3 pm, actually 4 pm"), filler asides and clearly counted lists.
3. If the rules are not certain, the text goes to Claude Haiku. The service keeps two Claude processes started, so you don't wait for Claude to start, and two Codex processes if you have Codex. Together they use about 650 MB of memory, or 430 MB without Codex. A model is asked, for example, for:
   - a word that is not in the word lists, often a misheard one,
   - a correction or command the rules can't apply safely,
   - a filler that might be a real word,
   - a list without a clear lead-in.

The rules don't fix grammar. They also can't notice a misheard word that is itself a real word, such as "their" for "there". Those are corrected only when something else in the dictation sends it to Claude.

### When something is down

| Problem | What is pasted |
| --- | --- |
| Claude is signed out or over its limit | Codex's cleanup |
| Claude is suddenly slow | The first time the text as the rules cleaned it, then Codex's cleanup |
| Codex can't answer either, or you don't have it | The text as the rules cleaned it |
| The service is not running | The text as the rules cleaned it, plus a notification |
| Nothing works | Your words as Hex transcribed them |

You wait at most 1.5 seconds for the models. After 40 words, each word adds 10 milliseconds, up to 2.5 seconds in total. If the service hangs instead of answering, Hex waits 3.5 seconds and then runs the rules itself.

After a failure of Claude, both models get each dictation for 3 minutes and the first good answer is pasted. A model that keeps failing is asked less often, with pauses that grow from 5 seconds to a minute, so an outage does not slow down every dictation. With a usage limit or a missing sign-in the pause is a minute from the start. When neither model answers, the dictation that checks whether they are back can take the full wait.

You get a macOS notification, at most every 10 minutes, when something needs you, such as a new sign-in, when three dictations in a row got only the rules, or when Claude failed three times in a row.

## Your own words

A word that is not in the word lists sends the dictation to Claude. To keep your names and jargon on the instant path, either:
- add them to Hex's vocabulary (`hex vocabulary add Kubernetes`), which Open Mic reads every 10 minutes, or
- add them to `~/.config/hex/known-words.txt`, separated by spaces or new lines. A change is picked up within half a minute.

`base-words.txt` in the same folder belongs to Open Mic, and every update replaces it.

## Privacy

- Dictations that the rules handle never leave your Mac.
- The others are sent to Anthropic through your Claude Code login.
- If you have Codex, some are also sent to OpenAI through your Codex login: while Claude can't answer, for 3 minutes after it failed, and when no started Claude is ready, for example right after you log in or after several dictations in quick succession. Both may then get the same dictation. To never use Codex, install with `OPEN_MIC_CODEX=off ./install.sh`. Updates keep that choice. To undo it, install once with `OPEN_MIC_CODEX="$(which codex)"`.
- Codex runs with settings of its own in `~/Library/Caches/open-mic`, without tools and without your Codex instructions. Only the sign-in is shared.
- The service listens only on 127.0.0.1 and requires the local token.
- The service log holds times, reasons and error messages. It never holds the dictated text.

## Known limits

- After three uncertain dictations in quick succession, the next one may wait for a new Claude or go to Codex.
- The first dictation after a long sleep or right after login may get only the rules.
- Doubled number words ("five five") are pasted as said.
- When the rules can't tell what you meant and no model gives an answer that passes the check, commands such as "cut that" stay in the text, together with the words they were meant to remove.

## If it doesn't work

1. **Words are pasted uncleaned.** Open Hex's Output pane and check that the Open Mic config is approved and Open Mic cleanup is on.
2. **You get a notification.** It names the reason. Most often, `claude` needs a new sign-in: run `claude` in a terminal. For Codex, run `codex login`.
3. **Anything else.** Read `~/Library/Logs/open-mic.log`, or run `./install.sh` again. It is safe to repeat.

## Development

```bash
python3 -m unittest discover -s tests   # the Hex config tests need Node 22.18 or newer
python3 bench/benchmark.py --rules-only
```

[docs/AUDIT.md](docs/AUDIT.md) lists every function with the problems found in it and their fixes, and the benchmark results.

## Uninstall

```bash
./uninstall.sh
```

This also turns Open Mic off in Hex and restores the config you had before. Your `known-words.txt` and any config backups are kept.

## License

MIT. See [LICENSE](LICENSE).
