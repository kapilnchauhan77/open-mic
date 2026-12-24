# Audit of Open Mic

An audit of every file in this repository, made on 20 to 24 December 2026 on an Apple silicon Mac with Hex 3.9.0. It lists the problems that were found, how each was fixed, and what every function does and costs.

## Summary

- The slowness had one main cause. macOS treated the service as background work and gave it and the Claude processes it starts very little processor time. The launchd file now sets `ProcessType` to `Interactive`.
- A dictation used to wait up to 15 seconds for a Claude that did not answer, and then lost its cleanup. Now it waits at most 1.5 seconds, or 2.5 seconds if it is long, and Codex or the local rules clean it.
- The rules changed or deleted words in some ordinary sentences. When they are not certain, they now keep the words and ask a model.
- Every problem that was rated critical or high is fixed.

## How it was checked

1. A first audit of the published version, file by file.
2. A second review of the rewritten version.
3. A third review of the fixes, each by an agent that had not written them.
4. A release check by three agents that had not seen the earlier work, a review of the service by a model of another maker, a check of those fixes by two more agents, and a comparison with the published version by two others. Several more rounds followed on the check of the models' answers. Below, each round has its own letters.
5. 309 automated tests. They use stand-ins for Hex, launchd, Claude and Codex.
6. Dictations sent to the real Claude and the real Codex.
7. A script compared every function in the Python files and the shell scripts with the table at the end of this document. All of them are in it.

## Benchmarks

`python3 bench/benchmark.py` on the same Mac. The service part uses stand-ins for the models that answer after 0.8 seconds (Claude) and 1.2 seconds (Codex), so it shows what the service adds and not how fast the models are. Other programs kept the Mac busy during both runs.

| Rules, processor time | Before | After |
| --- | --- | --- |
| Short dictation (7 words) | 0.05 ms | 0.12 ms |
| Medium (27 words) | 0.18 ms | 0.41 ms |
| Long (270 words) | 2.0 ms | 4.1 ms |
| Very long (2,700 words) | 76 ms | 48 ms |
| 200 cut commands | 5.3 ms | 28 ms |
| 1,000 numbers | 5.7 ms | 14 ms |
| 2,000 commas | 13 ms | 31 ms |
| 500 spaces in a row | 1,643 ms | 0.08 ms |
| One word of 5,000 letters | 2.4 ms | 3.9 ms |
| 2,000 apostrophes | 226 ms | 6.1 ms |
| Loading the rules, once | 84 ms, 32 MB | 175 ms, 63 MB |

Best of three runs that took turns.

| Service, time until the text is there | Before | After |
| --- | --- | --- |
| Service ready after its start | 0.3 s | 0.3 to 0.8 s |
| Dictation that the rules handle | 0.3 ms | 0.4 ms |
| 4 uncertain dictations in a row | 0.81, 0.81, 1.52, 0.81 s | 0.81, 0.81, 1.21 (Codex), 0.81 s |
| 2 uncertain dictations at once | 0.81 and 2.33 s | 0.81 and 0.81 s |
| Claude hangs, with Codex | 15 s each, cleanup lost | 1.50 s (rules), then 1.21 s each (Codex) |
| Claude hangs, without Codex | 15 s each, cleanup lost | 1.51 s twice, then at once (rules) |
| Claude refuses, with Codex | 0 to 1.53 s, cleanup lost | 1.21 s each (Codex) |
| Claude refuses, without Codex | 0 to 1.52 s, cleanup lost | at once (rules) |

The rules do more than before, so ordinary dictations take slightly longer. All of them still finish in a few milliseconds. The two extreme cases that took seconds are gone.

### Real models

With the real Claude Haiku and Codex, on a Mac under heavy load (load average 42 to 312):

| Situation | Answered by | Median | Slowest |
| --- | --- | --- | --- |
| Rules are certain | Rules | under 0.01 s | 0.01 s |
| Both models work | Claude (9 of 15 uncertain dictations) | 0.83 s | 1.36 s |
| Both models work | Codex (5 of 15) | 0.89 s | 1.03 s |
| Both models work | Neither in time (1 of 15, a long dictation) | 1.78 s | 1.78 s |
| Claude hangs | Codex (12 of 15) | 0.93 s | 1.49 s |
| Claude hangs | Neither in time (3 of 15) | 1.52 to 1.73 s | 1.73 s |
| Claude is signed out | Codex (10 of 10) | 1.05 s | 1.55 s |
| Claude hangs, no Codex | Rules | 1.6 s at first, then mostly at once | 1.6 s |

A dictation in the first second after the service starts got the text of the rules after 1.55 seconds.

## Known limits

- Of 185 real dictations, 37% needed a model. The others were cleaned by the rules alone.
- The last test with new dictations had 60 of them, written by a reviewer before looking at the changes. The check refused 5 of 73 right answers and accepted 5 of 57 wrong ones, down from 12 before the fixes. The clear mistakes among those 5 and in the reviewer's follow-up cases are fixed too. Three wrong answers stay accepted, because their dictations can be meant both ways. No new dictations were tried after that, so others will slip through. The wrong answers were invented to be hard. They don't show how often a model really answers that way.
- When an answer is refused, the command and the words it was meant to remove stay in the text, where you can see them. A trial in which the service carried out the command itself removed the wrong words in three cases, so it was taken out.
- If Claude fails late, Codex has only about 0.7 seconds left, and it usually needs 0.9. You then get the text of the rules. Asking Codex earlier would send more dictations to OpenAI.
- "Delete the last sentence" always needs a model. In a test with 54 such commands, Claude carried out 46 and Codex 43. The others were pasted as said, and no other sentence was lost. In a later test with 49 hard dictations, Claude made 13 mistakes. The check refused all of them, and one correct answer too, which it now accepts.
- Hex pastes the words uncleaned until a new or changed config is approved in its Output pane, and only a notification tells you.
- The check of the answers can't find every mistake. The tests hold 1,765 right and wrong answers to spoken commands and corrections, and it judges all of them correctly, but people speak in more ways than that.
- After three uncertain dictations in quick succession, the next one may wait for a new Claude or go to Codex.
- The first dictation after a long sleep or right after login may get only the rules.
- The rules can't notice a misheard word that is itself a real word, and they don't fix grammar.
- Doubled number words ("five five") are pasted as said.
- Hex's own approval of the config can't be tested automatically.


## First audit: problems in the published version


### Rules

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| RT1 | critical | A word repeated across a comma was removed as a stutter | Only the, a, an, my and and are joined across a comma. Other repeats stay as spoken and are flagged unless two clauses clearly meet. | fixed |
| RT2 | high | Correct double words, spelled letters and numbers were collapsed | Only a short list of words is collapsed. Letters, numbers and emphasis are kept, and other doubles go to Claude. | fixed |
| RT3 | high | 'Forget that' plus a clause deleted the sentence before it | _is_request treats 'forget that' followed by a word as ordinary speech, so nothing is cut. | fixed |
| RT4 | critical | A cut in mid-sentence deleted everything except the replacement word | Short replacements and sentences with several clauses go to Claude. A full replacement sentence still replaces the whole previous one, as the README says. | fixed |
| RT5 | high | With a lead word before the command, the cancelled sentence was pasted | Lead words are removed before the rule looks for the sentence. A lead word standing alone as a sentence goes to Claude. | fixed |
| RT6 | high | Fillers after the, a, this, each or a number were left in | After this, these, each, one, same, every, per, another or a number, the comma goes when a noun follows. It stays before a new clause or preposition. Unclear cases are flagged hesitation. | fixed |
| RT7 | medium | The real words ER, mm and uh-huh were deleted | Capital ER, mm near units or numbers, and uh-huh are protected. Doubtful cases are flagged 'hesitation'. | fixed |
| RT8 | medium | A filler at a sentence end took the full stop with it | _settle keeps the sentence mark where a filler was removed, and uh huh and uh oh are kept. | fixed |
| RT9 | medium | Repeated phrases were neither fixed nor sent to Claude | _repeated_phrase finds repeats of 2 to 4 words and sends the dictation to Claude. | fixed |
| RT10 | high | Common spoken corrections and edit commands were missed | "Scratch, uh, that" is again the command. "John no Sarah" is flagged self-correction. | fixed |
| RT11 | medium | The filler 'like' after I, you, we or they was accepted | After I/you/we/they, "like" before any -ed verb that runs on, common irregular pasts and auxiliaries is flagged. After he/she/it, "like" without a helper verb is flagged. A rare irregular past after I/you/we/they that is not in the list can still pass. | fixed |
| RT12 | high | Everyday words were unknown, so ordinary dictations went to Claude | 34 spoken forms and exclamations were added to base-words.txt, among them gonna, wanna, gotta, kinda, lemme, dunno, haha and congrats. | fixed |
| RT13 | medium | Ordinary uses of sorry, wait, rather, actually and like were flagged | Each word now has its own check for ordinary use. Some doubtful uses still go to Claude, which the README says. | fixed |
| RT14 | medium | Hmm, Umm and Mhm counted as unknown words | The word check runs after fillers are removed, and mhm, hmm and huh count as known. | fixed |
| RT15 | medium | New words in known-words.txt needed a restart, and phrases never matched | The service checks the two lists every 5 seconds and reads every word on a line. The README says within half a minute. | fixed |
| RT16 | low | A word file that is not UTF-8 stopped the service | Bad bytes are replaced instead of raising an error, and a line in the log names the file. | fixed |
| RT17 | high | Dr., p.m. or No. 5 was taken as the sentence start | Sen., Gov., Rep., Pres., Lt. never end a sentence. Capitalised short months and days do not before a digit; elsewhere they are "maybe", so a cut is flagged. "He sat." still ends one. | fixed |
| RT18 | low | 'please' after the command was kept as a sentence | _apply_cuts removes an optional 'please' together with the command. | fixed |
| RT19 | high | 'new line' as a noun was treated as a command | The command counts only after punctuation or a line break. Anywhere else it goes to Claude. | fixed |
| SK1 | critical | After a full stop, 'scratch that' plus one word deleted the whole sentence | _full_clause requires a replacement that can stand alone, otherwise Claude decides. | fixed |
| SK2 | high | A cut in the second paragraph also deleted the first paragraph | A sentence that holds a spoken break or several clauses is never cut. Claude does the comma version, the rules do the other. | fixed |
| SK3 | low | Real stutters on is, do, go or so were pasted silently | Doubled so, that, there, now are kept and flagged repeat at a sentence start or before a subject, helper verb or "what". "so so", "that that helps" and "There, there" stay instant. Doubled number words ("five five") are still not flagged. | partly |
| SK4 | medium | Saying the command twice deleted two sentences | A second command right after the first is not a full replacement, so nothing is cut and Claude decides. | fixed |
| SC1 | high | File names, addresses and abbreviations got spaces and capitals | _tidy no longer adds spaces after dots. Text is repaired only where a rule changed something. | fixed |
| SC2 | critical | A correction replaced only the end of a longer number | The value must start after a space or bracket, both values must be the same kind, and parts of longer numbers are refused. | fixed |
| SC3 | critical | A correction after 'not' or 'can't' reversed the meaning | The rule stops when the clause has a negation, or when 'sorry' stands with a full stop. | fixed |
| SC4 | high | The words comma, semicolon and full stop became marks in instructions | Same change as R-F4: decided by sentence shape instead of a verb list, so fix, check, move and others keep the word and are flagged. | fixed |
| SC5 | medium | 'question mark' as a noun after an adjective became a symbol | "question mark" becomes ? only when the clause asks something. Any adjective before it is then safe; the text is kept and flagged. | fixed |
| SC6 | medium | Spoken marks after this, week or time were left as words | The noun list for 'period' no longer blocks other marks, and leftover marks at the end are flagged. | fixed |
| SC7 | medium | 'a second' as time became list item 2 | Every counting word must start a clause, otherwise Claude decides. | fixed |
| SC8 | high | Ordinary sentences with one and two became numbered lists | An item that holds a comma followed by a verb ("a leak, was fixed") is a sentence, so the text is kept and flagged list. | fixed |
| SC9 | medium | The last list item was cut at Dr. or Mr. | Uses the same abbreviations as RT17, so "book the Jan. 5 flight" and "call Sen. Smith" stay whole items. | fixed |
| SC10 | high | 'one PM' meaning a person became '1 pm' | Spelled 'one PM' becomes a time only after words such as at or around. Rare 'two PM' phrases can still be changed. | fixed |
| SC11 | medium | After p.m. any capital letter started a new sentence | Same change as R-F8. "5 p.m. London time" and "9 a.m. New York time" are not split. | fixed |
| SC12 | medium | Dotted a.m. or p.m. without a digit hour was broken apart | _tidy no longer touches dots inside words, so the time stays as Hex wrote it. | fixed |
| SC13 | medium | Corrections with 'no' or 'nope' were pasted without a flag | 'no' and 'nope' now count as correction words, in the rule and in the final check. | fixed |
| SC14 | medium | Removing a filler also removed a comma the sentence needed | _filler_gap decides whether the comma stays. After a noun it cannot tell, so Claude decides. | fixed |
| SC15 | low | A full stop was added after a comma, ellipsis or closed quote | _tidy adds the full stop only when no end mark is there, also inside closing quotes. | fixed |
| SC16 | low | An ellipsis became one full stop and a new sentence | Three dots are kept as they are, also where a rule edits next to them. | fixed |
| SC17 | medium | The word after vs., ft. or max. got a capital | _tidy capitalises only the start of the text and of each line, not every word after a full stop. | fixed |
| SC18 | medium | The space before .5 or .py was removed | A space before a dot is removed only when the dot ends a sentence. | fixed |
| SC19 | medium | Cutting everything asked Claude, then pasted the cancelled words | An empty result is now a finished answer, and the Hex config accepts an empty block. | fixed |
| SC20 | low | Many correction words in a row took seconds | The repeated group no longer has two optional spaces next to each other, so the work grows evenly with length. | fixed |
| SC21 | low | Many commas or spaces made the cost grow with the square | Rules look back at most 200 characters, and spaces are reduced first. | fixed |
| SC22 | low | The variable i was changed to I | i stays small after letter, increment, return, print, and before linking words or a third-person verb ("i has", "i is"). "i was", "i always", "i think" still become I. | fixed |
| SC23 | low | The last list item lost its question mark | _lists keeps a question or exclamation mark at the end of the last item. | fixed |
| M1 | high | ', you know?' turned a statement into a question | The filler is removed only before a full stop or the end. With a question mark Claude decides. | fixed |
| M2 | medium | Spelled times were half converted, such as 'four 10 pm' | A spelled hour with another number before it is left in words. | fixed |
| M3 | medium | The space after a spoken mark was lost before digits or quotes | The rule puts the space back after every mark it writes. | fixed |
| M4 | medium | A dictation starting with '.5' became '5' | _opening_marks keeps a leading dot when a letter or digit follows it. | fixed |
| M5 | medium | A colon was added after a question or exclamation mark | The colon is added only when the lead-in does not end in a question or exclamation mark. | fixed |
| M6 | medium | The last item's extra sentence moved to a separate paragraph | A sentence after the last item gets its own paragraph only when it plainly closes (thanks, let me know, a question). Any other keeps the text as said and is flagged list. | fixed |
| M7 | low | Lists counted in digits were pasted as one line | Digits 1, 2, ... after a list noun are seen without marks and flagged list. "bugs 1 and 2", "1 week and 2 days", "step 1 ... step 2" and lists already on lines stay instant. | fixed |

### Service, Hex config and prompt

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| SV1 | high | Missing claude at startup stopped the whole service | Pool starts workers lazily, logs the failure, backs off, and searches usual folders. Rules keep answering. | fixed |
| SV2 | high | Claude refusal delayed dictations and told nobody | Refusal returns rules text at once, Claude is skipped for 60 s, one notification names the reason. | fixed |
| SV3 | high | Timeouts did not fit together and stuck requests held the lock | One 1.5 to 2.5 s deadline, stuck worker killed, no lock while answering. Slow answers are dropped by the documented cap. | fixed |
| SV4 | low | One failed start ended the background refresh thread | keep_fresh catches every job's error and continues; start failures back off and retry. | fixed |
| SV5 | low | Failed replacement start lost the warm spare's answer | The warm spare is checked out first; replacement starts in the background and the used worker is stopped. | fixed |
| SV6 | medium | Reply without a final block was logged as cleaned | check_answer rejects it, logs it, asks once more, then returns rules text marked partial. | fixed |
| SV7 | low | Claude dying mid-answer ignored the warm spare | ask_models asks the spare if more than 0.7 s of the deadline remains. | fixed |
| SV8 | medium | Hex error reply wiped the vocabulary list | Non-zero exit or missing entries list raises, so the last list stays and the failure is logged. | fixed |
| SV9 | low | Failed vocabulary load waited ten minutes; one bad entry dropped all | Retry starts at 15 s and doubles; non-string terms are skipped. | fixed |
| SV10 | low | Flooding claude output bypassed the reply limit | ask waits on an outcome queue with an absolute deadline; the worker is then killed. | fixed |
| SV11 | low | Invalid UTF-8 byte killed the reader thread | Pipes use errors=replace and non-JSON lines are skipped. | fixed |
| SV12 | medium | Log did not explain timeouts, exits or restart loops | Reasons and stderr are logged unless they repeat dictated words; failed starts back off from 30 s. | fixed |
| SV13 | low | Idle workers are restarted all day | Refresh is now every 45 minutes: 64 Claude starts a day instead of 288, plus 64 Codex. Idle restarts remain. | partly |
| SV14 | low | Used worker was replaced late | retire starts the replacement as soon as the answer is in. | fixed |
| SV15 | low | First dictation after long sleep finds no warm worker | Checks every 5 s and returns by the deadline, but that first dictation may get rules text only. | partly |
| SV16 | low | Claude started and success logged before the port opened | main opens the port first and exits before starting any model. | fixed |
| SV17 | low | Silent and malformed connections hung or logged tracebacks | 5 s socket timeout and 400 replies with one log line. | fixed |
| SV18 | low | launchd could throttle the service | The plist sets ProcessType Interactive. | fixed |
| SVM1 | medium | Fully cancelled dictation pasted the cancelled words | Rules return empty with no flag, and the service and config accept empty. | fixed |
| SVM2 | medium | known-words.txt edits needed a restart | keep_fresh reloads changed word files every 5 s. | fixed |
| SVM3 | low | Both workers refreshed at once left none warm | check replaces one per round and keeps the old one until the new one is added. | fixed |
| SVM4 | low | Service did not know where the installer found hex | Installer writes OPEN_MIC_HEX into the launchd job. | fixed |
| SVM5 | low | Script claude could not find Node in the service | Installer passes node's folder as OPEN_MIC_PATH and checks that a model answers, warning otherwise. | fixed |
| HC1 | high | Slow Claude cost 18 s, two calls, then raw text | Service answers within 2.5 s; a hung service costs 3.5 s plus local rules, with no model restart. | fixed |
| HC2 | medium | Long flagged dictations cannot be cleaned by a model | Deadline grows to 2.5 s only; README states the cap and that rules text is then pasted. | accepted |
| HC3 | medium | Service failure sent every dictation to Anthropic | Fallback runs cleanup_rules.py locally; no CLI model call remains in the config. | fixed |
| HC4 | medium | Spoken commands in the prompt were neither applied nor flagged | All three inputs are now flagged, so a model applies them. | fixed |
| HC5 | medium | Every failure was silent | Notifications for a down service or unusable Claude, at most every 10 minutes. Unapproved config is documented. | fixed |
| HC6 | low | Two final blocks or named tags silently dropped text | Two blocks are rejected; named tags are kept whole, in service and config. | fixed |
| HC7 | medium | Prompt told Claude to delete real 'remove that' requests | Prompt says requests to the reader are not commands; the two examples are no longer flagged. | fixed |
| HC8 | medium | Per-app Hex modes skipped Open Mic without notice | Installer lists the modes without Open Mic and README explains how to add it. | fixed |
| HC9 | low | README promised grammar fixes and had wrong table rows | The README no longer promises grammar fixes. It says what the rules can't correct. | fixed |
| HC10 | low | Prompt lists uncounted parallel steps, rules keep them as prose | Left as it is. The rules keep such steps as a sentence, a model may write them as a list. | accepted |
| MS1 | high | 'Forget that' plus a clause deleted the previous sentence | Both sentences are now kept as said. | fixed |
| MS2 | medium | A fully cancelled dictation could never be cancelled | Rules decide empty without a model and the config pastes nothing. | fixed |
| MS3 | medium | Moved claude command disabled even the instant rules | Service listens without claude and searches usual folders; the config falls back to local rules. | fixed |
| MS4 | medium | Open Mic ran after lowercase and no-period steps and undid them | If Hex's own steps run before open-mic in the default mode, one note names them, says open-mic should come first, and how: turn it off in the Output pane and run install.sh again, which puts it first. The order is not changed. Other modes are not checked, because the installer never adds open-mic there. | fixed |

### Installer and uninstaller

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| INS-1 | high | Installing over an own Hex config broke selected transformations | Install stops before changes. Gap: --no-service with Hex closed still replaces the config (backed up). | fixed |
| INS-2 | medium | hex.config.js plus new .ts made Hex load nothing | The .js file is moved to a backup and uninstall restores it. A selected custom transformation stops the install. | fixed |
| INS-3 | high | Edits to Open Mic's config were lost without backup | A stored hash detects edits. Reinstall and uninstall save a private .edited copy; selected added transformations stop the install. | fixed |
| INS-4 | medium | Uninstall silently left open-mic selected when Hex failed | Uninstall removes files, prints what to do in Hex, and exits 1. | fixed |
| INS-5 | high | Stopped Hex ended the install with no message | Hex is read before any change. Later failures print a message. README says Hex must be open. | fixed |
| INS-6 | high | Installer reported success although Claude did not work | If only Codex answers in three tries, a warning says that Claude did not answer, that Codex works until it does, that dictations go to OpenAI, to run claude in a terminal, and where the log is. The last lines name Codex. The macOS notification for a crashing Claude is in src/ and was not touched. | fixed |
| INS-7 | medium | Unknown flags and --help ran a full install | Arguments are parsed; help prints usage and unknown arguments fail without changes. | fixed |
| INS-8 | medium | Failed install left config replaced and job restarting | Checks run first, the config is written last, and a failed start restores or removes the job. | fixed |
| INS-9 | low | Bootstrap right after bootout could fail and stop the service | Waits for unload, retries bootstrap five times, restores the old job, and says what to do. Real launchctl race unverified. | fixed |
| INS-10 | medium | Any program answering on the port passed as Open Mic | Port is checked on every install and readiness needs the exact Open Mic reply. | fixed |
| INS-11 | low | Upgrades never delivered new shipped words | Shipped words are in base-words.txt, replaced every install; known-words.txt holds only the user's. | fixed |
| INS-12 | medium | New known words needed a service restart | The service reloads changed word lists every 5 seconds; README says within half a minute. | fixed |
| INS-13 | low | Installing to another folder reported success and could not work | Full install refuses OPEN_MIC_DIR. After --no-service elsewhere, plain uninstall still leaves files; uninstall needs OPEN_MIC_DIR. | fixed |
| INS-14 | low | Bad paths and ports were accepted and failed later | Paths are made absolute, commands must be executable files, and ports must be 1024 to 65535. | fixed |
| INS-15 | medium | A custom port was forgotten on reinstall | The port is read from the installed plist when OPEN_MIC_PORT is unset. | fixed |
| INS-16 | medium | npm claude without node on the service PATH failed | The folder of node is stored in the plist and added to the models' PATH. | fixed |
| INS-17 | medium | Open Mic missing from per-app modes and nobody said | Installer lists modes without open-mic and README explains it. | fixed |
| INS-19 | medium | README did not help check, troubleshoot or update | Test phrases, troubleshooting, log path, update steps and the tested Hex version are in the README. | fixed |
| INS-20 | low | Uninstall claimed removals that did not happen and left the log | Says when nothing was installed, lists only existing kept files, and deletes the log. | fixed |
| INS-21 | medium | Service down sent every dictation to Claude | The Hex config now runs only the local rules when the service fails; it never calls a model. | fixed |
| INS-22 | medium | No test covered the full install or failures | Stand-in launchctl and failure switches cover full install, uninstall, failures and the Hex config. The CI runs them on an Intel Mac. | fixed |
| INS-M1 | high | A moved claude stopped the whole service | Service starts without claude, searches the usual folders, and logs which one it uses. | fixed |
| INS-M2 | medium | open-mic ran last and undid Lowercase and No final period | If Hex's own steps run before open-mic in the default mode, one note names them, says open-mic should come first, and how: turn it off in the Output pane and run install.sh again, which puts it first. The order is not changed. Other modes are not checked, because the installer never adds open-mic there. | fixed |
| INS-M3 | low | Readiness curl could hang forever | curl has a time limit and the loop gives up after 30 s; a silent listener is now refused by the port check. | fixed |
| INS-M4 | medium | Uninstall left open-mic in per-app modes | Uninstall edits both default_mode and modes, writing only what changed. | fixed |

## Second review: problems in the rewritten version


### Service, Hex config and prompt

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| S-S1 | medium | One passing error from a working model turns that model off for 60 s. Without Codex, or when both models have one bad moment, every dictation in the next minute is pasted uncleaned and no model is asked. Only `timeout` gets a second chance on the next dictation. `refused` and `exited` do not. | Only LASTING kinds pause a model for RECHECK_S (60 s). A passing failure (timeout, refused, exited) pauses for 0, 5, 10, 20, 40, then 60 s by failures in a row, and a good answer resets it. | fixed |
| S-S2 | medium | Long dictations that cannot be rewritten within the 2.5 s cap count as model failures. After two of them Claude is off for 60 s, and after three Codex is too. Short dictations that follow are then pasted uncleaned although both models are healthy. | A timeout of a dictation over LONG_WORDS words changes neither the failure count nor the pause. It only marks the model until its next good answer, so the next dictation asks both. It does not start the 3-minute trouble window, because running out of time on a long text says nothing about short ones. | fixed |
| S-S3 | medium | A Codex `error` event with willRetry true is treated as the final failure. Codex sends it when a connection drops and it reconnects by itself. The worker is killed while Codex is still answering, and Codex is then left alone for 60 s. This hits exactly when Claude is down and Codex is the only model left. | Codex error events with willRetry true are ignored unless their kind is in LASTING (limit, signed-out). The stand-in's final refusals now say willRetry false, and it has a new 'reconnect' answer. | fixed |
| S-S4 | medium | The second time both models are out, the person is never told. `told` is cleared only when Claude cleans a dictation. If Claude stays broken and Codex works in between, the identical message is suppressed without a time limit. | Notices keeps two sets of messages already told. The 'only basic cleanup' set is cleared by any cleaned dictation, the 'Codex cleans up' set only when Claude cleans one. A second outage is told again, and no message repeats within one outage. The 10-minute limit is unchanged. | fixed |
| S-S5 | medium | Real Claude Code messages are sorted into the wrong kind. "Out of usage" messages count as a passing error, so the person is not told. A short server-side slowdown counts as the usage limit, so the person gets a false notification at once. | error_kind treats 'out of (extra) usage' and 'reached your ... limit' as limits, and 'not your usage limit' as a passing refusal. | fixed |
| S-S6 | low | When a Claude update makes the command exit with an error every time, Codex takes over every dictation for good and nobody is told. `exited` is not in LASTING, so cleaned() stays silent however long it lasts. | Model.misses counts Claude's failures in a row for any reason. From TELL_AFTER (3) on, the person is told that Codex cleans up, once per reason until Claude cleans a dictation again. | fixed |
| S-S7 | low | Dictated text reaches the log when the dictation has only words of one or two letters or words in COMMON_WORDS and the model's error message quotes it. With no telling words left, the check has nothing to find and lets the message through. | The verifier's version: the message is withheld when there is dictated text and it has no telling words, or one of them occurs in the message. A worker's text is now set only when the question is sent, so failures before that keep their reason. | fixed |
| S-V1 | medium | When Claude fails late, Codex never gets that dictation, and nothing is remembered for the next one. (a) One good Claude answer clears a timeout at once, so a Claude that is slow now and then gives uncleaned text each time and nobody is told. (b) If Claude's answers are unusable and take 0.9 s, every dictation is uncleaned without end and Codex is never asked, although it is healthy. | After a timeout or unusable answer, healthy() is False for TROUBLE_S (3 min), also after a good answer in between, so both models are asked at once within the same limit. When only Claude can be asked, it still gets its second try in that time. | fixed |
| S-V2 | medium | A short network gap turns cleanup off for a full minute after the network is back. Two or three dictations during a gap of about 8 s, for example while Wi-Fi reconnects, use up the one free retry for timeouts. The fix proposed for S1 would not cover this. | Same growing pause as S1. After timeouts at 0, 4 and 7 s, the next dictation (15 s in the test) is cleaned. | fixed |
| S-V3 | low | After a new sign-in, cleanup can stay off for about three minutes. When a worker reports `signed-out`, only that worker is replaced. The other idle workers were also started before the sign-in, they are handed out first, and each one costs another 60 s pause. | After signed-out, idle workers are replaced in the last fifth of the 60 s pause, so the next try is made by a fresh one. If the worker that failed was older than 60 s, there is no pause: new workers start at once and the next dictation asks them. That real commands read the sign-in only at start is still an assumption. | fixed |

### Rules

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| R-F1 | critical | When the speaker contradicts a source ("the website says 5 pm. Actually, it's 6 pm"), the rules rewrite what the source said and drop the contradiction. The result has no flag, so no model sees it. The published version does the same. | "it's/it is" and "change/move it to" no longer join two values. After a reporting verb (says, told, thought, asked) the first value is never replaced. The text stays as said and is flagged self-correction. | fixed |
| R-F2 | critical | "..., so cut that." and "..., but forget that." are ordinary instructions or remarks to the reader. The rules treat them as edit commands and delete the sentence before them, with no flag. This is new: the published version flagged them. | so, and, but are no longer lead words of a cut command. "..., so cut that." keeps the full text and is flagged ambiguous-cut. | fixed |
| R-F3 | medium | "one am" as a verb and "three PM tools" as product management are turned into clock times without a flag. The published version does the same. | Without dots, a spelled hour or capital PM is a time only where a time fits. A plural noun after it, or "one am" without at/before/until, leaves the words as said. Side effect: "Is one pm okay?" and "Six pm it is." keep the spelled number. | fixed |
| R-F4 | medium | "comma", "semicolon" and "question mark" used as nouns without an article are replaced by the symbol, so the thing the sentence is about disappears. No flag is raised. Dictated coding instructions often drop the article. The rule only refuses after a fixed word list that lacks be, have, forgot, require, expects, prefer, skip, omit, escape and in. | A mark word becomes a symbol only when the sentence shape is clear: a greeting, or a new clause after it. After a verb, in a noun phrase, or anything else, it stays and is flagged spoken-punctuation. | fixed |
| R-F5 | high | ", like," that introduces quoted speech, or that is the verb, is removed without a flag and leaves a broken sentence. This is new for the quoted-speech form: the published version flagged it as discourse-filler. | ", like," after a form of be is removed only before a plain description ("really slow", "a doctor", "5 pm"). Quotes and "would you, like, some tea" stay and are flagged discourse-filler. | fixed |
| R-F6 | medium | "X A, a ..." is treated as a stutter, so the article and the comma go and the label merges with its description. No flag is raised. The published version does the same. | A capital "A" in mid-sentence followed by ", a" is a label, not a stutter. | fixed |
| R-F7 | high | When "um" or "uh" separates two statements after it, that, you or not, the comma is removed as well and the two run together, without a flag. The published version kept a comma here. | After it, you, that or not as an object, the comma stays. If the next word may belong to the same clause it is also flagged hesitation ("I did not say that, Anna did."). As subject ("Can you, um, open it") the comma goes. | fixed |
| R-F8 | medium | "a.m." or "p.m." followed by a capitalised word that is not a weekday, month or listed zone gets a full stop, which cuts the sentence in two without a flag. The published version does the same. | The dot of p.m. becomes a full stop only when a full sentence came before and a clause starts after. "London time" and "On Monday at 3 p.m. I ..." give "3 pm" without a stop. Unclear cases keep "3 p.m.", which reads right both ways. | fixed |
| R-F9 | low | A hesitation right after an opening quote leaves a space inside the quote. This is new. A hesitation between dashes leaves two dashes, as the published version also does. | No space is left after an opening quote, one of two dashes goes, and a quotation that is only "Um," is kept. | fixed |
| R-F10 | low | Dictating only "Hmm." or "Hmm?" as a chat reply pastes nothing. The published version pasted "Hmm?" as said. | A dictation of only Hmm is pasted as said, with no flag. "Um." alone still pastes nothing. | fixed |
| R-M1 | high | "Cut that, please." and "Cut that, and ..." are requests to the reader, but the rules delete the sentence before them with no flag. The "please" form can empty the whole dictation. | "Cut/forget that, please" and any cut command followed by and, then, so, but, also or plus is kept and flagged ambiguous-cut. "Scratch that, please." still deletes, as an existing test requires. | fixed |
| R-M2 | medium | "My wife and I, I'm sure, ..." is treated as a stutter, so "I" is dropped and the sentence gets a different subject. The function recognises "Sam and I" and "you and I", but not a lowercase noun such as wife, boss, manager, team or client. | "My wife and I" and "the team and I" are recognised as a finished subject. "and I I think" is flagged repeat. | fixed |
| R-M3 | medium | When the speaker talks about the sound itself ("um", "uh", "ah"), the word is deleted and the sentence loses its object or says something else. Only a few words before it are protected (word, filler, remove, delete, strip, saying, called, spelled). "say", "said", "keep", "contains" and "is" are not. | After say, said, keep, contains, hear, write, type, or before "a word" and "and uh", the sound is the subject: it stays and is flagged hesitation. "I'd say um ten people" is still cleaned. | fixed |
| R-M4 | low | A correction with a plain "no" that has no comma after it is neither fixed nor flagged, so both values are pasted. The comment says a correction word that is left alone still sends the dictation to Claude, but that is not true for "no". | A bare "no" between two values, two names, or before the/my/these after a noun is flagged self-correction. "There is no Sarah here" and "no 5 dollar bills" stay instant. | fixed |
| R-M5 | low | Removing a hesitation leaves small visible defects without a flag: a doubled article, a doubled ellipsis, or a comma between a helper verb and its verb. | "a, uh, an issue" gives "an issue", two ellipses become one, and won't, can't, isn't and similar run on without a comma. Other article pairs ("the a report") are flagged repeat. | fixed |

### Installer and uninstaller

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| I-I1 | medium | The 'approve the config in Hex' step is not shown again after an interrupted update, and is never shown by --no-service or by the 'Hex did not accept' error. Every dictation is then pasted uncleaned and the installer does not say why. | The marker .open-mic-approve is written before the config changes. on_exit prints the approval step on every ending: normal, --no-service, Hex refused, Ctrl-C, and errors after the first basic checks. Only a complete normal install deletes it. uninstall.sh removes it. Nothing is printed for a folder Hex does not read. | fixed |
| I-I2 | medium | An update forgets a claude or codex path chosen with OPEN_MIC_CLAUDE or OPEN_MIC_CODEX. Only the port and 'off' are read back from the installed job. | Without the variables, the installed job's claude and codex paths are used while they are executable, else PATH. Empty codex is looked up again and 'off' stays. One line 'Commands in use: claude is ..., codex is ...' is always printed. The installed node folder is also kept if node is no longer on PATH, because a kept npm claude needs it. | fixed |
| I-I3 | low | Every update from the published version claims that the person edited Open Mic's config, and leaves a permanent extra copy. | Without a stored hash the message is 'Your previous Open Mic config was saved as ...'. The copy is still made and still kept after uninstall. | fixed |
| I-I4 | medium | OPEN_MIC_CODEX=off is lost when a first install fails, and the error tells the person to run a command that turns Codex on. | All printed retry commands repeat the OPEN_MIC_* variables given for that run, not only OPEN_MIC_CODEX=off, and the quoted path of install.sh. Exception: the port-taken error says OPEN_MIC_PORT=NUMBER instead of the busy port. | fixed |
| I-I5 | low | After a failed update the installer says 'Your previous Open Mic is running again' without checking that it answers. | undo says 'Your previous Open Mic was started again.' It adds 'It cannot work until port N is free.' when the old port is still taken after up to 5 s. | fixed |
| I-I6 | low | An interruption between moving the person's hex.config.js aside and writing hex.config.ts leaves no Hex config, and uninstall does not bring theirs back. | uninstall.sh restores the newest backup whenever neither hex.config.ts nor hex.config.js exists. By the code this also covers an uninstall interrupted between removing the config and restoring the backup, but that exact point has no test. | fixed |
| I-I7 | low | The README links to docs/AUDIT.md, which is not in the repository. | This document. | fixed |
| I-V1 | medium | When Codex works, a Claude that always crashes is never reported, neither by the installer nor by a notification. Every dictation that needs a model then goes to OpenAI and the person believes Claude is used. | If only Codex answers in three tries, a warning says that Claude did not answer, that Codex works until it does, that dictations go to OpenAI, to run claude in a terminal, and where the log is. The last lines name Codex. The macOS notification for a crashing Claude is in src/ and was not touched. | fixed |
| I-V2 | medium | If claude needs about 4 s to start, the installer's own check uses up its two tries on processes that are still starting. The service then leaves Claude alone for 60 s, and the installer says that no model answered and tells the person to sign in. | The installer first waits up to 15 s until the log since this start says '&lt;claude> is ready after' or '&lt;claude> did not start', then asks. It waits for Claude, not for any model, because Codex is often ready first and would make a slow Claude look broken. | fixed |
| I-V3 | medium | A person who follows step 3 of the installer's own advice, adding their transformation to Open Mic's hex.config.ts and turning it on, can no longer update or repair Open Mic. Every later ./install.sh stops with the same error, also when Open Mic's part of the config has not changed. | The config is rendered before the checks. If it matches the stored hash, the edited hex.config.ts and the hash stay and the update goes on, with one line on how to get Open Mic's own version back. I added one condition: the edited file must still hold the right address and token, otherwise it is saved and replaced. | fixed |
| I-V4 | medium | Removing a second copy with OPEN_MIC_DIR=&lt;folder> ./uninstall.sh also removes the working main installation's service, log and Hex selection. | If OPEN_MIC_DIR is not the job's folder (~/.config/hex when no job is installed), only that folder's files go. The service, log, cache and Hex settings stay, and the output says so. The same folder written in another way, such as with a trailing slash, is recognised. | fixed |
| I-V5 | low | The printed command to turn Codex off does not work when the repository path contains a space, because the path is not quoted. | Printed install.sh and uninstall.sh paths and variable values go through printf %q. | fixed |
| I-V6 | low | If hex.config.ts is a link, for example into a dotfiles folder, uninstall brings back a plain copy and the link is lost. | The backup uses cp -pR, so a link stays a link. A link whose target is missing is saved and restored too. | fixed |

### Everything together

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| W-W1 | medium | Taking back a whole dictation pastes it, command included, whenever the rules call the cut ambiguous. A correct empty answer from the model is always rejected. | check_answer accepts an empty final when ambiguous-cut is flagged and the text ends with CUT_COMMAND, optional please and punctuation. Stricter than asked: the command must follow punctuation or a lead word such as 'no', and a question mark refuses it, so requests are not lost. 'Never mind that.' is not in CUT_COMMAND, so it still pastes the rules' text. | fixed |
| W-W2 | medium | When Codex is signed out, nobody is told. The notification names only Claude's limit, so the person does not learn that signing in to Codex would restore cleanup. | The 'only basic cleanup' message adds Codex's reason when that is a lasting one: '... the Claude usage limit is reached. Codex is not signed in.' The install.sh sentence about Codex is not my file and is unchanged. | fixed |
| W-W3 | medium | The tests stay green with the localhost-only promise, start at login, restart after a crash, tool lockdown, the sleep clock and the extra time for long dictations all broken. | Tests now cover the listening socket, Claude's exact arguments, Codex's settings, the sleep clock, the wait by length, start at login and restart after a crash. Each planted break made a test fail. | fixed |
| W-W4 | low | The line 'Claude hangs, 4 in a row' does not measure a hanging Claude. It runs about 4 s after the refusals, while Claude is still blocked for a minute, so Claude is never asked. | The outage part of the benchmark starts a fresh service for each kind of outage, with and without Codex. | fixed |
| W-W5 | low | The word counts in the benchmark labels are wrong. | The labels now show the counted words: 7, 27, 270 and 2,700. | fixed |
| W-W6 | low | The README links to docs/AUDIT.md, which does not exist. | This document. | fixed |
| W-W7 | low | Two outage claims are not true. A slow Claude does not give you Codex's cleanup the first time, and finding out that Claude is back can cost up to 1.5 s. | The README says what the first slow dictation gets and that checking a failed model can take the full wait. | fixed |
| W-W8 | medium | After a sleep longer than an hour, the first dictation that needs a model can be left uncleaned after a full wait, with healthy models. A second one straight after it blocks both models for a minute. | A worker that was still starting at the deadline gives the new kind 'starting', which is not a failure of the model. It never got the dictation, so it goes back to the pool and answers the next one instead of being killed. Tested with slow starts. The 2-hour clock jump of the original report was not rerun. | fixed |
| W-W9 | low | Everyone who updates from the published version is told that they edited Open Mic's config, although they did not. | Without a stored hash the message is 'Your previous Open Mic config was saved as ...'. The copy is still made and still kept after uninstall. | fixed |
| W-W10 | medium | An update silently drops a custom OPEN_MIC_CLAUDE or OPEN_MIC_CODEX path, although the port and 'off' are kept. | Without the variables, the installed job's claude and codex paths are used while they are executable, else PATH. Empty codex is looked up again and 'off' stays. One line 'Commands in use: claude is ..., codex is ...' is always printed. The installed node folder is also kept if node is no longer on PATH, because a kept npm claude needs it. | fixed |
| W-V1 | medium | A Claude that only needs 4 to 5 s to start is treated as an outage. The installer then says that no model answered and tells the person to sign in, and the first minute after an install or a login has no cleanup. | Same change as W8. I simulated the installer's probes (one, then 1 s pause) with stand-ins and the shipped limits: start delays of 2.5, 4, 5 and 8 s are answered by Claude at the probe at 2.5, 5, 5 and 7.5 s. The old code gave no answer within 30 s for 4, 5 and 8 s. install.sh itself was not run with a slow start. | fixed |
| W-V2 | medium | A few long dictations in a row that miss the time limit switch off cleanup of short ones for a minute, although the models answer short ones in time. | Same change as S-S2. | fixed |
| W-V3 | medium | Nothing tests the shipped values that decide whether Codex can rescue a dictation and how soon Claude is asked again. | The shipped BACKUP_NEEDS_S must be at most half of MAX_WAIT_S, and one fallback test runs with the shipped wait. The Memory tests run with the shipped pauses. Planting BACKUP_NEEDS_S = 5 and RECHECK_S = 86400 makes them fail. | fixed |
| W-V4 | low | Dictations also go to OpenAI while Claude is healthy. The Privacy section and the installer say that this happens only while Claude cannot answer, is slow or was failing. | The README and the installer say when dictations also go to OpenAI while Claude is healthy. | fixed |
| W-V5 | low | Installing Codex after Open Mic has no effect until install.sh is run again, and nothing says so. | The installer and the README say to run install.sh again after installing Codex. | fixed |

## Third review: problems in the fixes themselves

A different agent checked each set of fixes.


### Rules

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| R-C1 | medium | New regression. When a dictation opens with a hesitation and has a second one after "you", "it" or "that", the rules now paste a wrong comma: "Can you, open it?". Usually there is no flag. This is the code comment's own example with a leading "Um". The first removal leaves the EDIT marker and a space at the clause start, so the ^ in SUBJECT_FIRST never matches. | The clause before a hesitation is now read from the text already cleaned, so an earlier "Um," no longer hides "can you". "Um, can you, uh, open it?" gives "Can you open it?". "What, um, happened?" is also fixed. Before a second filler, a wh-word inside a clause is now flagged instead of getting a comma. | fixed |
| R-C2 | medium | New regression from the R-F7 fix. After "it", "you", "that" or "not" as an object, the rules now paste a comma in the middle of ordinary phrases, with no flag. Before the change these were clean. I inserted ", um," at 508 word gaps in 40 ordinary sentences: 18 gaps that came out exactly right before now get a wrong comma. | _gap_after_object and _gap_after_not decide from what follows it/you/that/not. A preposition, particle or "to" drops the comma, a new statement keeps it, anything else is flagged. "I'll let you, um, know." is clean, and "Take that, um, book." is flagged. | fixed |
| R-C3 | medium | New regression from the "5, um, people" fix. After any number, a plural noun loses the comma even when it starts a new clause. The number then counts the noun and the sentence says something else, with no flag. | A number joins a plural noun only when the noun ends its phrase and no word before the number lets it stand alone (at, by, turns, room). "By 6, um, trains stop running." is flagged. "In 5, um, minutes" and "We need two, uh, chairs." stay clean. | fixed |
| R-C4 | medium | New regression from the R-missed-M5 fix. Negated helpers now lose the comma unless a subject word follows. A short refusal followed by a new remark is run together, with no flag. "Another" in NEVER_ENDS does the same. | _gap_after_helper keeps a comma when a new statement, request or remark follows a helper, negated or not. "another" is handled like "this". Silent merges in my grid of 1,326 joined remarks fell from 300 to 54. Most of those also read as one clause ("I can't, um, call me later"). | fixed |
| R-C5 | medium | R-F5 is only partly solved. Reported speech after ", like," still loses its opening and gives a broken or false statement with no flag when the quote starts with a/an/the/my, a number, or so/really/too. _full_clause should catch these, but its verb list lacks died, fired, hit, broke and similar. | ", like," after a be-verb is dropped only when a description follows and that sentence has no verb of its own. "He was, like, my phone died." is now flagged as said. "It was, like, a really long meeting." stays instant. | fixed |
| R-C6 | medium | R-F4, SC4 and SC5 are only partly solved. "Exclamation mark", "full stop" and "question mark" used as nouns still turn into the symbol with no flag when the verb or adjective is not listed. DETERMINED_MARK is never applied to "full stop", and any question word in the clause makes "question mark" a command. | The mark names are commands only if the clause does not end on a verb that needs an object, and only if no determiner, adjective or continuing phrase makes them nouns. "The title lacks exclamation mark." keeps its words and is flagged. | fixed |
| R-C7 | medium | New regression. Digit times in capitals are converted only next to listed words, so one sentence now mixes styles: "9 AM to 5 pm". "AM" followed by "to" or "and" is missing from TIME_AFTER. "One pm" in small letters is no longer converted after is, by, from, to or do. The rule for "one" is not needed: removing it leaves R-F3 fixed and all tests pass. | A digit with AM or PM is a time wherever it stands, so both ends of "9 AM to 5 PM" change. Only "one am" and "one PM" still need a time word beside them. "I for one am with you" and "3 PM tools" are unchanged. | fixed |
| R-C8 | medium | Speed regression. Many ordinary dictations with spoken marks that the rules finished at once are now flagged and wait for a model. If the models fail, the literal words "full stop" or "question mark" are pasted. Any verb after I/we/they/can/should/to that is not in NO_OBJECT is taken as naming the mark, and one-word openers must be on a list. | _speaks_its_marks detects a dictation with no typed marks inside and a spoken stop at its end. Its marks are then all commands unless they are clearly nouns. "I understand full stop" gives "I understand." with no flag. "He came to a grinding full stop" stays flagged. | fixed |
| R-C9 | low | R-missed-M3 is only partly solved: with other verbs the named sound is still deleted without a flag. The new rule also over-flags. Without commas, "She said um she would come" and "I need um a word with you" were cleaned at once before and now wait for a model. | _names_the_sound keeps um when a noun is needed there and a preposition, verb or sentence end follows. "There is um in the title." stays as said and is flagged. "I need um a word with you." becomes "I need a word with you." with no flag. | fixed |
| R-C10 | low | R-F1 and M6 still fail for near variants with no flag. REPORTED lacks read, mentions, states, lists, has and estimate, so what a source said is rewritten. CLOSING accepts please, when, where, what, which and do, so a sentence about the last list item is still split into its own paragraph. | A full-stop correction is made at once only for the speaker's own plan. Reported values (sign read, email mentions) are flagged. After a list, a closing request or question leaves the list, unless it refers back with it/them/him, which is flagged. | fixed |
| R-C11 | low | I broke 89 changed conditions one at a time and 39 went unnoticed. Three of them change nothing observable and look redundant: the "one" rule gives only unwanted changes, and the "letter/increment/return/print" look-behinds and "gonna, gotta, wanna" change none of my inputs. The important unprotected behaviours are in the reproduction. | All 22 mutations I ran fail a test. They cover the listed conditions that still exist, the i look-behinds, gonna/gotta/wanna and the "a an" tests. Conditions that no input needed were removed. The i look-behinds were also blind to capitals ("Print i first." gave "Print I"), now fixed. | fixed |

### Service, Hex config and prompt

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| S-C1 | medium | Regression, and S-missed-V1 is only partly fixed. A Claude `refused` or `exited` failure that comes after about 0.8 s is also too late for Codex, but only `timeout` and `unusable` set trouble_until. One good Claude answer clears everything, so a Claude that fails late now and then loses each of those dictations, with no notice. Before the change the 60 s pause handed them to Codex. | Real: 6 of 12 were partial for both refuse and die at 0.95 s. Every failure outside LASTING now sets trouble_until. A timeout of a long text sets it for long texts only, so short ones stay on Claude alone. Same run now: 1 of 12 partial for refuse, die and hang. In the long/short run 1 of 4 long texts is partial, before it was 4 of 4. | fixed |
| S-C2 | medium | Regression. One worker that hangs while starting now blocks a warm one next to it. _give_back puts the unready worker at the front of `idle`, and check_out always takes the first. Every dictation gets the stuck worker until it is over 10 s old, then one more fails as `timeout`. Before the change the stuck worker was killed after one dictation. | Real: 4 partial in a row and a notice. check_out now takes a worker that said it is ready first, else the oldest. warm() alone would choose the stuck worker again once it is 10 s old. _give_back uses the same order, so a hanging worker never pushes a ready one out of the pool. Same run now: 12 of 12 by Claude, with and without Codex, no notice. | fixed |
| S-C3 | medium | An empty model answer is accepted for a dictation of any length that ends with a cut command. The prompt says a cut removes only the sentence or clause just before it. If the model empties the whole text, several finished sentences are lost silently: nothing is pasted, no notice, and the source says `claude`. The old check caught this. I have not seen a real model make this mistake. | Real. takes_everything_back replaces ends_with_cut. It allows at most one sentence before the command, after removing lead words. It refuses a line break inside that sentence, a command in quotes and a command after a colon. It also refuses 'open the old file and delete that', a likely request. All three texts from the report now keep the rules' text. | fixed |
| S-C4 | low | Regression. A timeout on a text of more than 40 words never pauses the model. During a real outage, for example offline, someone who dictates paragraphs waits the full limit for every one, for as long as the outage lasts. README line 92 promises that an outage does not slow down every dictation. | Real: 14 of 14 waited, 22.1 s. Each Model keeps two records, for short and long dictations. A long timeout counts only in the long record, with the same doubling pause. Any good answer ends both pauses. Same run with both models hanging: 8 of 14 waited, 12.7 s, and 6 of the last 9 came at once. One model alone is tried at 0, 3, 12, 24 and 48 s. | fixed |
| S-C5 | low | W-W1 still fails for some ways to take everything back. The prompt also tells the model to obey `never mind that` and `scrap that`, and the rules flag them as ambiguous-cut, but CUT_COMMAND does not know them. `and scratch that` and text without punctuation fail too. The work list's own evidence names `Never mind that.` | Real. The service has its own pattern with the 8 commands that cleanup-prompt.txt tells the model to obey, so scrap that and never mind that count. The flag stays required. 'and'/'so' are lead words, but directly before cut, delete, remove or forget they mean a request. 4 of the 5 texts now paste nothing. The unpunctuated one is still refused, as the report allows. | fixed |
| S-C6 | low | Regression for a Claude that answers dictations but never confirms the initialize request. Its question is now held back until the worker is 10 s old. Each worker answers once, so after two dictations the next ones are uncleaned. Before, the question waited in the pipe and was answered. The current Claude does confirm, so this needs a changed Claude version. | Real: 5 of 8 were partial. When a Claude worker answers without ever having said it is ready, the class remembers that, and later workers get their question at once. The next answer from a worker that did say it is ready switches this off again. Same run now: 8 of 8 by Claude. | fixed |
| S-C7 | low | Three changed behaviours are not covered by any test. (a) told_backup is cleared when Claude cleans again, which is what makes a second Claude outage known. (b) `starting` does not pause the model, the core of W-W8 and W-missed-V1. (c) _give_back keeps the pool at its size. The code is right in all three cases today. | Real: each of the three breaks passed the whole old test_server suite. Each one now makes at least one test fail. The code was already right in all three cases, so these tests also pass on the old code. | fixed |

### Installer and uninstaller

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| I-C-1 | medium | Regression: a damaged or outdated Open Mic hex.config.ts is no longer repaired by install.sh. Any file that still contains 'Written by Open Mic', the service URL and the token counts as 'your additions' and stays, also when the transformation itself is missing or cut off. | Real: a cut-off file and an older version's file both stayed. install.sh now keeps an edited hex.config.ts only if every line of the newly rendered config is still in it, in order. Otherwise it saves the file as .edited and writes a new one, or stops first if a selected transformation would be lost. This replaces the marker, URL and token greps. | fixed |
| I-C-2 | medium | I-I4 is only partly fixed. After a first install with OPEN_MIC_CODEX=off that stops on a busy port, the first advice is still 'Stop that program and run install.sh again', without the off. Following it turns Codex on. The 'did not answer' error gives no command to repeat at all. | Real. The busy-port error now says 'Stop that program and run &lt;full command>', and the 'did not answer' error adds 'To try again, run &lt;full command>'. Both repeat OPEN_MIC_CODEX=off and the other variables that were set. The hint about kept additions also prints the full command, because it dropped OPEN_MIC_DIR and --no-service. | fixed |
| I-C-3 | medium | Regression from I-I2: a saved claude that exists but no longer runs is kept on every update, although a healthy claude is on PATH. The warning tells the person to run 'claude' in a terminal, which starts the healthy one, so the advice finds nothing wrong and repeating install.sh never helps. | Real: the printed 'claude' started the healthy program, not the failing one. Both warnings now name the full path of the claude in use. If PATH has a different claude, they add 'To use it instead, run: OPEN_MIC_CLAUDE=&lt;path> &lt;install.sh>'. The installer does not switch by itself, so a chosen claude is never replaced silently. | fixed |
| I-C-4 | low | No test covers the guard that keeps uninstall from overwriting the person's current config with an older backup. The restore now runs on every uninstall, not only after an Open Mic config was removed, so this guard is the only protection. | Real test gap; uninstall.sh was already correct and is unchanged. The test now has an older backup next to a newer own hex.config.ts, then next to a newer own hex.config.js. Removing either half of the guard in a copy makes it fail. | fixed |
| I-C-5 | low | Three fixed behaviours can be undone without a failing test: the approval step when only the Hex selection changed, the rule that Codex counts only the third time, and the full retry command in the 'your own transformations' error. | Real test gaps; install.sh was already correct here. Tests now cover the approval step after Open Mic was deselected in Hex, a Claude that hangs once while Codex answers, and the printed step 2 command, which is run and must keep Codex off. Each of the three mutations now fails a test. | fixed |

## Release check: problems in the finished version

Three agents who had not seen the earlier work checked the finished version, and a model of another maker (Codex) reviewed the service. After those fixes, two more agents tried to break the last changes with about 600 dictations (L-F5 to L-F9). A last comparison of about 1,800 dictations with the published version found L-G1 to L-G5. Reviews of the next changes found L-H1 to L-H6, and the review of those fixes found L-J1 to L-J5. Two more agents then checked the rewritten parts (L-K1 to L-K8), and so did a model of another maker (L-M1). Eight more agents then invented realistic dictations or tried to break the result (L-N1 to L-N10). A check of those fixes with 831 dictation and answer pairs found L-P1 to L-P8, and the next one, with 554 pairs, found L-Q1 to L-Q7. The last two checks, with 100 and 120 new dictations, found L-T1 to L-T6. A reviewer checked those fixes and then the fixes for that review (L-U1 to L-U5).

| ID | Severity | Problem | Fix | Status |
| --- | --- | --- | --- | --- |
| L-R1 | medium | "new line" between commas in a list of characters became a line break | After a word such as tab, space or comma, and before "or" or "and", it stays and a model decides. | fixed |
| L-R2 | low | A correction after an ellipsis or a dash ("at 3... no, 4") was not noticed | It is flagged when a name or a number follows. | fixed |
| L-R3 | low | An ellipsis after "5 pm" lost a dot | Only a single dot counts as part of the time. | fixed |
| L-R4 | low | "Cancel my 4 pm." became "4 p.m." | The dots are used only when text follows. | fixed |
| L-S1 | medium | With "never mind that" in the dictation, an answer that also dropped an unrelated sentence was accepted | The service checks that every sentence the command can't mean is still there. Otherwise the text of the rules is pasted. | fixed |
| L-S2 | medium | If Claude fails late, after about 0.9 seconds, there is no time left to ask Codex | Only the first failure costs this. For 3 minutes after it both models are asked at once. | accepted |
| L-S3 | low | An answer can arrive up to 0.1 seconds after the limit | None. It is not noticeable. | accepted |
| L-S4 | low | A key in an error message of a model could reach the log | Long runs of letters and digits are hidden. | fixed |
| L-F1 | medium | The new check for lost sentences could be passed by a short sentence before the command, or by one word in common | Only filler sentences are skipped. L-F6 replaced the comparison of words. | fixed |
| L-F2 | medium | The same check split "Dr. Chen" into two sentences and refused a good answer | It uses the sentence rule of the cleanup rules, which knows abbreviations. | fixed |
| L-F3 | low | A key without digits could still reach the log | Very long runs and what follows "Bearer" are hidden. | fixed |
| L-F4 | low | "tab, new line, space, or comma" and "at 3... No, 4" were still missed | Both are recognised. | fixed |
| L-F5 | high | "The launch is in March. That's wrong. Scratch that. We ship in April." kept the sentence about March and nothing showed it | An aside is no longer taken for the sentence that was meant. A model decides. | fixed |
| L-F6 | medium | The check for lost sentences accepted 31 of 59 wrong answers and refused 20 of 73 correct ones in a test with hard cases | It compares only words that belong to one sentence, and it also checks what follows the command: 7 of 59 accepted, 2 of 77 refused. | fixed |
| L-F7 | medium | "New line" in a list of characters was lost when it came first or last, and a real "new line" after "quote" or "space" needed a model | Both sides of the words are looked at. | fixed |
| L-F8 | low | "$50... no, $60" and "3 -- no, at 4" were not noticed as corrections | They go to a model. | fixed |
| L-F9 | low | Names of options and models were hidden in the log, and a password in a proxy address was not | The pattern for keys is narrower for the first and covers the second. | fixed |
| L-G1 | high | The comma beside a removed filler was dropped where a new sentence starts: "How are you, um, did you get my email?" lost its comma. The published version kept it | The comma stays after a complete question and before a new clause. When it is unclear, a model decides. | fixed |
| L-G2 | high | Correct answers to "delete the last sentence" and "never mind the video" were refused by the check for lost sentences | Both kinds of command are recognised. | fixed |
| L-G3 | medium | "That's not what I meant. Scratch that." removed the remark and kept the sentence that was meant | Short remarks about the words themselves are recognised by their form and no longer by a fixed list. | fixed |
| L-G4 | low | Doubled contractions, a spoken comma before "but I" and lists with fillers needed a model, which the published version handled at once | The rules handle them again. | fixed |
| L-G5 | low | "Is 3 p.m. OK?" got a full stop in the middle | It stays one sentence. | fixed |
| L-H1 | high | The meaning of "delete the last sentence" was guessed. The command was often pasted as said, and correct answers to it were refused | A model decides what it refers to, and the check of the answer knows the command, remarks beside it and numbers written as digits. | fixed |
| L-H2 | high | Correct answers were refused when a remark and the command share a sentence ("That sounds harsh, scratch that.") or a new value follows ("scratch that, make it sixty euros") | Both forms are recognised. | fixed |
| L-H3 | low | "Is dinner at 7 p.m. OK if I bring Sam?" got a full stop in the middle | The time stays as said when it is unclear. | fixed |
| L-H4 | low | "How are you, um, so sorry about yesterday" lost its comma | The comma stays and a model decides. | fixed |
| L-H5 | low | After "scratch that" twice in a row, two corrections in one dictation, or a short remark such as "Wrong month.", a correct answer can be refused | The check of the answer was rewritten. It compares every sentence of the dictation with the answer, in order and with numbers as digits, and works out which sentences the commands may have removed. | fixed |
| L-H6 | low | After "delete the last sentence, please" an answer that removes only the command is accepted | The same check refuses an answer in which the sentence that was taken back is still there. | fixed |
| L-J1 | high | Nothing told the person while Hex waited for approval of the config and pasted uncleaned words | The service reads Hex's own state files and shows a notification, again every hour. It stays quiet while Hex is closed or Open Mic is switched off. | fixed |
| L-J2 | high | "Oh shoot, scratch that." or "The date is wrong. Scratch that." removed only the remark, and nothing showed that the wrong sentence stayed | A short sentence before the command that may be a remark goes to a model. | fixed |
| L-J3 | high | The check accepted wrong answers: one of two sentences removed, a changed number lost, a sentence further back lost, or the sentence kept with its number written differently | The rewritten check refuses them. The 52 dictations of the review with 138 answers are tests now. | fixed |
| L-J4 | low | "Scratch the last, uh, sentence." and "Delete the last five sentences." were not recognised as commands | They are. | fixed |
| L-J5 | low | "Why is it, um, not working?", "I called Tom comma and he said yes" and "letter, new line, number one" needed a model, and "3 p.m. Okay, talk soon" could lose its full stop | The rules handle them. | fixed |
| L-K1 | high | The check accepted answers in which a sentence of common words ("I will be there.") was lost, or stayed although it was taken back | Such sentences are compared word for word. | fixed |
| L-K2 | high | The check accepted answers that lost the correction after the command, an item of a counted list, or the sentence before one that starts with "This" or "That" | Everything that was not taken back must be there with its numbers. The number of a list item no longer counts as the item. | fixed |
| L-K3 | high | "Never mind Rita" after "Paul and Rita are coming" accepted an answer that kept Rita and dropped Paul | The named thing must be gone and the rest must be there. | fixed |
| L-K4 | high | A sentence that was taken back was not noticed when the answer joined it to its neighbour ("Friday and Saturday") or wrote its number as "$12.50", "80k" or "15-20" | A word that only that sentence has shows that it stayed. These forms of numbers are compared. | fixed |
| L-K5 | low | Correct answers were refused after "the door code is ..." and "Delete the last sentence. And the one before that." | Both are recognised. | fixed |
| L-K6 | high | "Change of plans, scratch that." and "Let me check the calendar real quick. Scratch that." removed only the remark | What follows the command shows which sentence was meant. When that is unclear, a model decides. | fixed |
| L-K7 | medium | Changes of this round kept a wrong comma in "delete, um, the last slide", asked a model without need after "We should hire two people. Scratch that." and turned "Alt comma" into a comma | The rules handle them again. | fixed |
| L-K8 | low | The approval notice could appear after a crash of Hex, or when Hex has no settings yet | The service checks that Hex runs and that Open Mic is chosen. | fixed |
| L-M1 | medium | Review by a model of another maker: "Joanna" and "Joanne" were the same word for the check, two "Delete the last sentence" could count as one, and a text without spaces was not limited | Words are compared without their endings, each such command must take something, and the limit counts the words that are compared. | fixed |
| L-N1 | critical | With one short remark or a restated sentence near a command, the wrong sentence could go: "I would say we cache it. Scratch that. I would say we load it first." | What is said again after the command shows which sentence was meant. | fixed |
| L-N2 | critical | The check accepted answers that lost what was said after a command: "Scratch that, they want changes first." or "Never mind, I sold it already." | What follows a command always stays, also when it gives the reason. Only words about the wording itself may go ("that sounds rude"). | fixed |
| L-N3 | critical | A replaced detail could take too much along or too little: "Pain in the left knee since Monday, scratch that, right knee" became "Pain in the right knee" | The check counts what the new words can stand for. The old detail must be gone and the rest must be there. | fixed |
| L-N4 | major | A "not" could get lost with a replaced detail: "I can't come on Friday, scratch that, Saturday." Also "Scratch that, not Ben" could take out Anna instead | Both are checked. | fixed |
| L-N5 | major | Phrases for the reader counted as commands: "Delete that and download the new one.", "People forget that.", "The judge will strike that.", "never mind what the landlord says" | They are recognised, and an answer that removes something for them is refused. | fixed |
| L-N6 | major | Without a command, nothing noticed when a whole sentence was missing from an answer | Such an answer is refused. | fixed |
| L-N7 | major | The rules joined "I told her, um. Her brother is coming." into one sentence | They join only after "a", "the", "my" and similar words. | fixed |
| L-N8 | low | A small raised digit ("5²") in an answer raised an error | It counts as a letter. | fixed |
| L-N9 | medium | "Bullet point" was pasted as said, and "Can you add a, um. A loading spinner" kept the full stop | The rules handle both. | fixed |
| L-N10 | high | As a trial, the service carried out a command itself after a wrong answer. A review found three ways in which this removed the wrong words | Removed again before it was published. After two bad answers the command stays in the text, where you can see it. | fixed |
| L-P1 | critical | A "not", "half" or "only" said after a command could be lost: "Delete that. Do not refund the customer before Friday." | An answer without that word is refused. | fixed |
| L-P2 | critical | A replacement could go to the wrong place: "the red folder to Ola and the green folder to Finn, scratch that, to Greta" gave Greta the red one | The last matching place has to change. | fixed |
| L-P3 | critical | Corrections without a command were hardly checked: "5 milligrams twice a day, no wait, 10 milligrams once a day" could be applied by half | All of the correction must be there, and no more than it replaces may go. | fixed |
| L-P4 | critical | The rules alone took "the twelfth of May", "my work phone" and "the start date" for sentences and removed too much | "May", "work" and "start" count as verbs only where they can be one. Otherwise a model is asked. | fixed |
| L-P5 | major | "Tell Mark the server is down, scratch that, the server is slow." lost "Tell Mark", also in "The rent is due Monday and the deposit is due Friday, scratch that, the deposit is due Thursday." | What stood before the repeated words must stay. The rules leave such cases to a model. | fixed |
| L-P6 | major | A name, an item or a number of the sentence after the command could be missing, and half of a sentence that was taken back could stay | Both are refused. | fixed |
| L-P7 | major | "That makes him sick" and "that is dangerous" counted as remarks about the wording, and "Ignore that." to the reader counted as a command | Only judgements of the wording count. "Ignore that" needs a new version of the sentence after it. | fixed |
| L-P8 | medium | Correct answers were refused: "Tuesday, scratch that, Tuesday morning", "scratch that to Omar", "3.5%" for "three and a half percent", "5 GB" | They are accepted. | fixed |
| L-Q1 | major | A correction in a sentence of its own could be ignored or applied by half: "Give her three at night. Actually, make that two at night." | All of the correction must be in the answer, and what it replaces must be gone. | fixed |
| L-Q2 | major | A lost "not" or "only" was noticed after a cut command but not in a correction: "Don't take it with coffee, no wait, with alcohol." | It is refused there too. | fixed |
| L-Q3 | major | "That's too negative, cut that." removed only the remark, and the sentence it was about stayed | The sentence before the remark has to go too. | fixed |
| L-Q4 | major | "Alice reviews the backend and Omar the frontend, scratch that, Lena" could replace Alice | The last matching name, day or place has to change. | fixed |
| L-Q5 | major | The replacement could land in the sentence before, and the corrected sentence was lost | An answer without the corrected sentence is refused. | fixed |
| L-Q6 | major | "At the library on Friday, no, at the town hall" could lose the Friday | A day or time may go only if the correction names a new one. | fixed |
| L-Q7 | medium | Correct answers were refused when a correction replaced a longer phrase ("at the new Vietnamese restaurant, no, at the burger place") or said "the brown one" | They are accepted. | fixed |
| L-T1 | major | For a correction, the check only looked for the new words. "Ask Ravi, I mean Rohan" could become "Ask Ravi and Rohan", and "the left eye. Sorry, the right eye" could stay left | The answer must now be the old sentence with one stretch replaced by the new words, at the last place that fits. | fixed |
| L-T2 | major | "Buy apples and pears, scratch that, plums" could lose the apples | The new words must stand where the last item was. | fixed |
| L-T3 | medium | Correct answers such as "the white shoes" for "the black shoes, no, the white ones" were refused | They are accepted. | fixed |
| L-T4 | major | "Some butter and two onions, no, three onions" could lose the butter | An answer that drops the earlier items of the list is refused. | fixed |
| L-T5 | medium | Correct answers were refused when the whole sentence was said again: "Emma will not come, no wait, Emma will come but late" | They are accepted. | fixed |
| L-T6 | low | An installer test failed now and then, because the stand-in for Codex was as fast as the one for Claude | The stand-in for Codex now takes half a second. The test then passed 25 times in a row. | fixed |
| L-U1 | major | When a correction starts with the same words, a lost "without" or "not" was accepted: "a cake without nuts for Leo, sorry, a cake for Mia" | A denial may go only if what it denies is said again. | fixed |
| L-U2 | major | "Sarah and Tom on Thursday, sorry, Friday" could lose Tom | A day replaces a day, a number replaces a number, and a list keeps its earlier items. | fixed |
| L-U3 | major | An answer could add a "without" or "not" that nobody said | It is refused. | fixed |
| L-U4 | major | "Monday at ten, no wait, the dentist is on Tuesday at ten" could become "Monday and Tuesday" | An answer that keeps both is refused. | fixed |
| L-U5 | major | The first fixes for L-U1 to L-U4 let "half", "right" and "only one" slip through | Those three relaxations were taken back. In return, a few more correct answers are refused, such as "now" for "right now". | fixed |
| L-U6 | low | The tests left temporary folders behind, 1,565 in two days | The stand-ins no longer write a cache into a folder that is already deleted. | fixed |
| L-U7 | low | The approval check could read Hex's files while Hex changes them, and then tell the person to approve a config that needs no approval. Found by the first full CI run | It reads the first file again and stays silent if that has changed. | fixed |
| L-U8 | low | The speed test of the rules had a fixed limit of 1 s, too short for a slow machine | It compares the time for the whole text with the time for half of it. | fixed |
| L-V1 | high | The check still accepted five clear mistakes in a test with new dictations. An earlier item of a list was lost ("Oma and Uncle Fred on Easter Sunday, sorry, Easter Monday"), "not too wide, but" lost its "not", and "we only accept cash, scratch that, cards" kept both | All five are refused, and no answer of a real model that was accepted before is refused now. | fixed |
| L-V4 | medium | The first version of the fixes for L-V1 refused natural right answers, such as after "not Monday, but Tuesday" or "no wait, Carla and I", and missed two variants of the same mistakes | Found by a comparison with the version before and by a review by another maker's model. The checks are narrower, and all these sentences are in the tests. | fixed |
| L-V5 | medium | Every 45 minutes the two waiting Claudes are replaced, the second one 5 s after the first. On an overloaded Mac the first new one was not ready by then, so for a few seconds none was, and a dictation got only the text of the rules | A waiting Claude or Codex is replaced only while the other one is ready. Found by the full test run on an Apple silicon Mac with a load average of about 200. | fixed |
| L-V6 | medium | A dictation that came while a waiting Claude was being replaced could take the ready one, and the old but ready one was then stopped, so only the new one was left, still starting. A Claude handed back during a start could also leave three waiting | When the new one has started, the pool looks again who is ready and how many are there. Found by an independent review. | fixed |
| L-V7 | medium | A correction after a sentence that itself contains "not": for "Do not buy red paint, sorry, not red, but blue" the check accepted "Do not buy red paint, but blue", and it refused right answers such as "Do not call Ben" | What is denied is compared with the sentence before, whether that one has a "not" or not. | fixed |
| L-V9 | low | A worker that expired while another one started still took up a place, and of three waiting ones the newest was stopped even if only that one was ready | Expired ones are removed first, then the least ready one goes. Found by the last independent review. | fixed |
| L-V10 | low | Two right answers are refused, so the spoken correction stays in the text: "The bag is scarlet, sorry, not red, but blue" and "soup and chicken on rice, no, rice noodles" without the chicken | Left as it is. In the first, what is denied was never said. The second can be meant both ways. | accepted |
| L-V8 | low | If the service is down, the rules start in a new process, which takes about 0.7 s and has a limit of 3 s. On a Mac with a load above 100 they probably missed it once in the tests | Then Hex pastes the words as transcribed, so nothing is lost. A longer limit would only delay the text. | accepted |
| L-V2 | low | Three mistakes in the same test are still accepted, such as "apples and pears and things, no, red plums" becoming only "red plums" | The dictation can be meant both ways, so a check can't tell. | accepted |
| L-V3 | low | 20 small functions, most of them inside other functions, had no row in the table below | Added. A script compared every function in the code with the table. | fixed |
| L-S5 | low | A Claude started before a new sign-in can report "signed out" once more | Costs at most one more minute without Claude. | accepted |

## Every function

The last column names the problems from the first audit that touched the function.


### `src/cleanup_rules.py`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Constants (word lists, patterns, markers, limits) | File names, word sets, compiled patterns and the 200-character look-back that the rules use. | Reading the macOS word list takes about 0.12 s once per start. The fixed lists need upkeep. | RT1, RT2, RT4, RT5, RT7, RT11, RT12, RT14, RT17, SK3, SC4, SC5, SC9, SC10, SC21 |
| _read_words | Reads every word from a list file, skips comments and survives a missing or badly saved file. | About 0.12 s for the macOS list, a few ms for the two small lists | RT15, RT16 |
| _stamps | Returns the change times of the two editable lists, to notice an edit. | none | RT15 |
| _load_words | Joins the macOS list, base-words.txt and known-words.txt into one set. | About 9 ms, because it copies 235,000 words | RT12, RT15, RT16 |
| refresh_words | Reloads the lists when one changed. The service calls it every 5 seconds. | Under 0.1 ms when nothing changed | RT15 |
| is_known | Says whether a word, or its stem without a common ending, is in the lists. | none | RT12, RT14, RT15 |
| unknown_words | Lists the words of a text that is_known does not know. | 0.11 ms for 300 words | RT12, RT14 |
| _prev_word | Returns the last word before a position, looking back 60 characters. | none | SC21 |
| _prev_token | Like _prev_word, but a number also counts. | none | RT7, SC2, M2 |
| _next_word | Returns the first word or number after a position. | none | none |
| _is_number | Says whether a token is a digit or a number word. | none | RT7, SC2, M2 |
| _clause | Returns what was said since the last sentence end, at most 200 characters back. | none | SC3 |
| _capitalize | Makes one letter a capital, unless a name such as iPhone or setup.py starts there. | none | SC1 |
| _full_stop | Decides whether a full stop ends a sentence: yes, no or maybe. | none in time. Abbreviations missing from its list (Jan., Sept., Sen.) count as a sentence end. | RT17, SC9, SC17 |
| _settle | Repairs spacing, marks and capitals only where a rule left a marker. Its inner add writes each kept part. | none | RT8, SC1, SC16, M3 |
| _squeeze | Reduces runs of spaces and blank lines so later patterns stay fast. | 0.05 ms for 300 words, and it runs 11 times per dictation | SC21 |
| _filler_gap | Decides whether a comma stays where a filler between commas is removed. | none in time. After this, each, one or a digit it leaves a wrong comma. | RT6, SC14 |
| _keep_guarded | Decides whether er, ah or mm is a real word, a filler or unclear. | none | RT6, RT7 |
| _remove_hesitations | Removes um, uh and similar sounds together with their commas. | 0.07 ms for 300 words | RT6, RT7, RT8, RT10, RT14 |
| _ends_on_subject | Notices 'so do I' and 'you and I', where I or we ends a clause. | none | RT2 |
| _collapse | Decides whether one doubled word is plainly a stutter. | none | RT1, RT2, SK3 |
| _remove_stutters | Removes plain stutters and flags repeats that may be meant. | 0.5 ms for 300 words and it runs twice. This is the largest share of the rules' time. | RT1, RT2, RT9, SK3 |
| _clauses_meet | Recognises 'If I tell you, you will', where the comma ends the first clause. | none | RT1 |
| _spelled | Says whether a doubled letter is part of a spelled word. | none | RT2 |
| _repeated_phrase | Finds a phrase of 2 to 4 words said twice in a row. | Three passes over all words, about 0.1 ms for 300 words | RT9 |
| _full_clause | Decides whether the words after a cut can replace the whole deleted sentence. | none | RT4, SK1, SK4 |
| _last_sentence | Finds where the last sentence starts, or says that it is unclear. | none in time. It relies on the abbreviation list of _full_stop. | RT17 |
| _is_request | Recognises 'can you delete that' and 'forget that I asked' as ordinary speech. | none | RT3 |
| _apply_cuts | Deletes the sentence before 'cut that', or flags the dictation when unsure. | 0.04 ms for 300 words | RT3, RT4, RT5, RT10, RT17, RT18, SK1, SK2, SK4 |
| _apply_layout | Turns a standalone 'new line' or 'new paragraph' into a break and flags other uses. | 0.03 ms for 300 words | RT19, SK2 |
| _is_mark | Decides whether 'comma' or 'question mark' is a command or a word. | none in time. It depends on word lists, so verbs and adjectives outside them give wrong marks. | SC4, SC5, SC6 |
| _spoken_punctuation | Replaces spoken marks with the symbol and keeps the space after it. | 0.03 ms for 300 words | SC4, SC5, SC6, SC21, M3 |
| _times | Writes spoken and dotted times as '3 pm'. Its inner fix handles one match. | 0.05 ms for 300 words | SC10, SC11, SC12, M2 |
| _kind | Names the kind of a value: time, money, weekday, month, number and so on. | none | SC2 |
| _self_corrections | Keeps the second of two equal kinds of values, as in '3 pm, actually 4 pm'. | 0.1 ms for 300 words | SC2, SC3, SC13, SC20 |
| _discourse_fillers | Removes 'you know', 'like', 'basically' and 'literally' when plainly asides. Inner functions: aside, closing, opening. | 0.04 ms for 300 words | RT11, SC14, M1 |
| _trim_item | Removes separators around a list item but keeps '-5', '.5' and 'U.S.'. | none | none |
| _digit_list | Notices items counted in digits after a list noun, so Claude can format them. | none in time. It misses digits with no punctuation before them. | M7 |
| _lists | Turns clearly counted items into a numbered list, or says that it is unsure. | 0.12 ms for 300 words | SC7, SC8, SC9, SC23, M5, M6, M7 |
| _ordinary_actually | Says whether 'actually' is ordinary speech and not a correction. | none | RT13 |
| _ordinary_wait | Says whether 'wait' is the verb or noun and not a correction. | none | RT13 |
| _ordinary_rather | Says whether 'rather' is a preference and not a correction. | none | RT13 |
| _ordinary_sorry | Says whether 'sorry' is an apology and not a correction. | none | RT13 |
| _has_self_correction | Finds spoken corrections that are still in the text, so Claude applies them. | 0.15 ms for 300 words | RT10, RT13, SC3, SC13 |
| _has_edit_command | Finds commands the rules never apply, such as 'never mind' and 'scrap that'. | 0.07 ms for 300 words | RT10 |
| _has_filler | Finds fillers still in the text that need judgment, mainly 'like' and 'kind of'. | 0.08 ms for 300 words. The verb list after 'like' is incomplete. | RT11, RT13 |
| _has_spoken_mark | Finds mark words still in the text that may be spoken punctuation. | 0.06 ms for 300 words | SC4, SC5, SC6 |
| _leftover_flags | Runs the checks for anything that still needs Claude and names the reasons. | 0.4 ms for 300 words, the second largest share | RT9, RT10, RT11, RT13, SC13 |
| _tidy | Fixes line starts, spaces before end marks, a lone i and the closing full stop. | 0.1 ms for 300 words | SC1, SC12, SC15, SC16, SC17, SC18, SC22, M4 |
| _opening_marks | Drops marks at the start of a text but keeps the dots of '.5' and '...well'. | none | M4 |
| clean | Runs all rules in order and returns the text and flags. Its inner step tidies after each rule. | 0.7 ms for 60 words, 2.6 ms for 300 words, 98 ms for 52,800 characters | RT14, SK2, SC19, SC21 |
| Command line block | Cleans the text from standard input and prints JSON, for when the service is down. | About 0.18 s per run, mostly loading the word list | SC19 |
| _settle.add | Adds one piece of the tidied text, with a capital letter if a sentence starts there. | small | see the function around it |
| _apply_layout.fix | Turns one spoken "new line" into a line break, or leaves it when it names a character. | small | see the function around it |
| _times.fix | Writes one spoken time, such as "three pm", or leaves it when it is unclear. | small | see the function around it |
| _self_corrections.fix | Replaces one value with the corrected one, or leaves both when they are of different kinds. | small | see the function around it |
| _discourse_fillers.aside | Judges one ", like," or ", you know," inside a sentence. | small | see the function around it |
| _discourse_fillers.closing | Judges one ", you know." at the end. | small | see the function around it |
| _discourse_fillers.opening | Judges one "You know, ..." at the start. | small | see the function around it |
| _digit_list.counted | Finds spoken numbers that count 1, 2, 3 without a gap. | small | see the function around it |
| clean.step | Runs one rule, tidies up and notes the flag if the rule was not sure. | small | see the function around it |
| _names_the_sound | Is a word such as "um" here the thing that is talked about? | small | added by the fixes |
| _starts_with_a_name | Does a capitalised word come next? | small | added by the fixes |
| opens_clause | Can this word start a clause of its own? | small | added by the fixes |
| _describes | Does "like" compare the words before it with a description? | small | added by the fixes |
| _sentence_words | The words up to the next sentence end, in small letters. | small | added by the fixes |
| _counts | "One, um, call the bank, two, uh, pay rent": the number counts the items. | small | added by the fixes |
| _gap_after_a_question | "What do you, um, think" goes on. | small | added by the fixes |
| _gap_before_a_noun | "this, um, file" and "5, um, people" lose the comma, "check this, um, I think" does not. | small | added by the fixes |
| _gap_before_preposition | "Put it, um, on the list", but "don't delete it, um, after the call we archive it". | small | added by the fixes |
| _gap_after_helper | "I can't, um, remember", but "I can't, um, the shop was closed". | small | added by the fixes |
| _gap_after_not | "I'm not, uh, sure", but "certainly not, um, call the police". | small | added by the fixes |
| _gap_after_object | After "you", "it" or "that": does the clause go on, or does a new one start? | small | added by the fixes |
| _restarts | "so so what", "There there is": doubled on purpose elsewhere, but here one is too many. | small | added by the fixes |
| is_aside | Is this about the words just said ("That's not what I meant") and not part of the text? | small | added by the fixes |
| may_be_aside | Can this, right beside a command, be about the words said before it? | small | added by the fixes |
| _is_remark_or_unclear | may_be_aside, or anything short that only points back: "That's an old figure.", "Wrong street." When this is wrong, a model is asked without need. | small | added by the fixes |
| _topics | The words that show what a sentence is about. | small | added by the fixes |
| says_again | Does `later` start like `earlier`: "The wedding is in Lisbon." and "The wedding is in Porto."? | small | added by the fixes |
| said_before_it | What comes in `earlier` before the words with which `later` starts: "Tell Mark" for "Tell Mark the server is down" and "the server is slow". | small | added by the fixes |
| _may_be_a_remark | Can the sentence before a command be about the one before it: "Too formal.", "Oh shoot", "I misread that."? | small | added by the fixes |
| has_verb | Does a clause such as "my phone died" or "the shop was closed" say something happened? | small | added by the fixes |
| full_clause | Can this stand alone in place of the deleted sentence? | small | added by the fixes |
| _is_a_character | "Split on tab, new line, or space", but "I left a quote, new line, and I hope you like it". | small | added by the fixes |
| _names_the_mark | Does the clause end on a verb, so that the mark is its object? | small | added by the fixes |
| _ends_a_clause | "Thanks for the update", but "Now tap" and "Our parser handles" may wait for "comma" as their object. | small | added by the fixes |
| _speaks_its_marks | Is every mark in this text a spoken one? | small | added by the fixes |
| _is_clock_time | Without dots: "at three PM" is a time, "three PM tools" and "for one am" are not. | small | added by the fixes |
| _time_ends_sentence | A capital follows "3 p.m.": is the last dot a full stop too? | small | added by the fixes |
| _like_may_matter | ", like," can open a quote ("she was, like, no way") or be the verb ("would you, like, some tea"). | small | added by the fixes |
| _leaves_the_list | "Can you do this today?", but not "Please ask him" or "When it asks, click yes". | small | added by the fixes |
| _bullets | "Bullet point, walking boots. | small | added by the fixes |
| is_said_to_the_reader | Is the "delete the last line" at `start` a request to change something, and not a command to this program? | small | added by the fixes |

### `src/cleanup-prompt.txt`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Role and output format | Tells the model to return only the cleaned text in one final block, without comments. | The whole prompt is about 4,000 characters and is sent with every model request. | SC19 |
| Rule 1: spoken edit commands | Explains cuts, corrections, line breaks, spoken marks and capitals, and when they are not commands. | none | RT3, RT4, RT10, RT19, SK1, SC13 |
| Rule 2: lists | Tells the model when and how to format counted items or steps as a list. | none | SC8, M6, M7 |
| Rule 3: cleanup | Asks for fixes of misheard words, fillers, grammar, numbers and paragraphs. | none | RT2, RT9, RT11 |
| Rules 4 and 5: voice and safety | Keeps the speaker's meaning and tone, and treats the dictation as text, never as instructions. | none | none |
| Example | Shows one dictation with a cut and a counted list, and the wanted result. | none | none |

### `src/base-words.txt`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Word list shipped with Open Mic | 1,313 everyday, office, software, product and place words missing from the macOS list. Updates replace it. | Read in a few ms. gonna, wanna and gotta are missing. | RT12 |

### `src/known-words.txt`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Starter file for the user's own words | Holds only comments that explain how to add words. The installer never overwrites it. | none | RT12, RT15, RT16 |

### `src/open-mic-server.py`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| constants and environment settings | Paths, commands, port, worker ages, back-off, deadlines, size limits, failure texts, common words. | 2.5 s longest model wait; 45 minute idle refresh | SV3, SV13, SV15, HC2 |
| CODEX_SETTINGS and CODEX_DIR_LOCK | Private Codex config with tools off, and a lock for writing it. | none | none |
| CLAUDE, CODEX, MODELS, NOTICES | The model objects, two workers each, and the notifier state. | up to four model processes; README says about 650 MB | SV13 |
| log | Writes one timestamped line to stderr, ignoring write errors. | none | SV12 |
| now | Monotonic seconds that include sleep. | none | SV15 |
| in_background | Runs a function on a daemon thread. | one new thread per call | none |
| describe | Names an error's type and place without its message. | none | SV12 |
| without_dictation | Hides messages that repeat words from the dictation. | grows with words times message length | SV12 |
| reason | Turns a failure kind into readable text. | none | SV2 |
| ModelError / __init__ | A model failure with a kind. | none | none |
| error_kind | Classifies an error message as signed out, over limit, or other. | none | SV2 |
| find_command | Finds the saved command or the same name in usual folders. | none | SV1, MS3 |
| read_file | Reads a text file or returns None. | none | none |
| transcript | Wraps text in transcript tags. | none | none |
| Worker (class) | One model process that answers one dictation. | process startup | SV14 |
| Worker.__init__ | Starts the process with a small environment and reader threads. | process start | SVM5, SV11 |
| Worker.environment | Extra environment; empty by default. | none | none |
| Worker._read_answers | Reads JSON events and reports exit or bad replies. | none | SV10, SV11, SV12 |
| Worker._read_complaints | Drains stderr into the tail buffer. | none | SV12 |
| Worker._note | Keeps the last 600 characters of non-answer output. | none | SV12 |
| Worker._exit_code | Waits briefly for the exit code and stderr. | up to 0.6 s on a background thread | SV12 |
| Worker.is_ready | Marks the worker ready and logs startup time. | none | none |
| Worker.answered | Queues an answer. | none | none |
| Worker.failed | Queues a failure and unblocks the asker. | none | SV12 |
| Worker.alive | Is the process running. | none | none |
| Worker.age | Seconds since start. | none | SV15 |
| Worker.warm | Ready, or old enough to be assumed ready. | none | SVM3 |
| Worker.usable | Alive, not failed, young enough, prompt unchanged. | one file stat | SV15 |
| Worker._prompt_changed | Detects an edited prompt file. | one file stat | none |
| Worker.last_words | Gets why an unasked worker failed. | waits up to 1 s | SV12 |
| Worker.send | Writes one JSON line to the process. | none | none |
| Worker.ask | Returns one answer or fails by the deadline. | model reply time, capped by the deadline | SV3, SV10, HC2 |
| Worker._signal | Signals the process group. | none | none |
| Worker.stop | Ends the process, killing it after 5 s. | up to 5 s on a background thread | SV5 |
| ClaudeWorker.command | Claude CLI arguments: Haiku, streaming JSON, no tools. | none | none |
| ClaudeWorker.begin | Sends initialize and accepts questions at once. | none | none |
| ClaudeWorker.question | Builds the user message. | none | none |
| ClaudeWorker.understand | Handles ready and result events. | none | SV2 |
| CodexWorker.command | Runs codex app-server. | none | none |
| CodexWorker.environment | Writes private Codex settings and links the sign-in. | small file work per start | none |
| CodexWorker.begin | Sends initialize. | none | none |
| CodexWorker._call | Sends one JSON-RPC call. | none | none |
| CodexWorker.question | Builds the turn/start call. | none | none |
| CodexWorker.understand | Opens the thread and collects the answer. | reads the prompt file once | none |
| CodexWorker._refused | Classifies a Codex error. | none | none |
| Pool.__init__ | Sets up idle and busy workers without starting any. | none | SV1 |
| Pool._start | Finds the command and starts one worker. | process start | SV1, MS3 |
| Pool._back_off | Delays background starts after failures and logs why. | none | SV4, SV12 |
| Pool._start_soon | Clears the back-off. | none | none |
| Pool._add | Adds a started worker and retires the one it replaces. | process start | SV5, SVM3 |
| Pool.fill | Starts workers until the pool is full. | process starts | SV4, SV14 |
| Pool._drop | Stops unusable workers and backs off for broken ones. | up to 1 s waiting for a reason | SV12 |
| Pool.check | Drops bad workers and refreshes one old worker. | idle restarts every 45 minutes | SV13, SV15, SVM3 |
| Pool.warm | Is any idle worker ready. | none | none |
| Pool.check_out | Takes a warm worker or starts one. | cold start when none is idle | SV5, SV15 |
| Pool.retire | Stops a used worker and refills in the background. | none | SV14 |
| Pool.clean | Asks one worker and checks the answer. | model reply time | SV5 |
| Pool.close | Kills all workers at shutdown. | none | none |
| Model.__init__ | Holds a pool and its failure state. | none | none |
| Model.may_be_asked | Has the rest period after a failure passed. | none | SV2 |
| Model.healthy | No recent failure and a warm worker. | none | none |
| Model.clean | Asks the pool and records success or failure. | model reply time | none |
| Model._failed | Rests a failed model for 60 s. | none | SV2, SV5 |
| Notices.__init__ | Sets miss count and last notice. | none | none |
| Notices.cleaned | Resets misses and reports a lasting Claude problem. | none | HC5 |
| Notices.missed | Notifies after three misses or a lasting failure. | none | SV2, HC5 |
| Notices._tell | Sends at most one notice per 10 minutes. | none | HC5 |
| notify | Shows a macOS notification. | osascript run on a background thread | HC5 |
| check_answer | Accepts one plausible final block and straightens quotes. | none | SV6, HC6, SVM1 |
| ask_models | Asks Claude, a backup, or both within one deadline. | up to the deadline plus 0.1 s | SV3, SV6, SV7 |
| ask_models.ask | Thread body that queues one model's result. | none | none |
| clean | Runs rules, then models, and always returns text. | model wait for flagged text | SV3, HC2, SVM1 |
| read_vocabulary | Reads Hex vocabulary words. | hex run, up to 10 s, background | SV8, SV9, SVM4 |
| refresh_vocabulary | Reloads vocabulary with retry back-off. | one hex run per 10 minutes | SV8, SV9 |
| limit_log | Empties the log above 1 MB. | none | none |
| keep_fresh | Keeps workers, word files and log in order. | wakes every 5 s | SV4, SVM2, SV15 |
| Handler (class settings) | HTTP handler with a 5 s socket timeout. | one thread per connection | SV17 |
| Handler.do_POST | Checks token and body, cleans, replies with source header. | rules plus model wait | SV17, HC6 |
| Handler._refuse | Drains the body and sends an error status. | reads at most 4 MB | SV17 |
| Handler.log_message | Silences default access logging. | none | none |
| Server.handle_error | Logs a request failure in one line. | none | SV17 |
| give_up | Logs and exits. | none | none |
| read_token | Reads the access token or exits. | none | none |
| main | Opens the port, starts upkeep, serves, closes workers. | rules load about 150 ms CPU, 61 MB at import | SV1, SV16 |
| ModelError.__init__ | Keeps the kind of failure and a detail for the log. | small | see the function around it |
| ClaudeWorker.ask | Asks at once if the prompt is loaded, or if this version of Claude never reports that it is ready. | small | added by the fixes |
| Record.__init__ | Starts with no failures. | small | see the function around it |
| Record.failed | Counts a failure and sets when the model may be asked again. That is a minute later if it can only be solved by the person, such as a sign-in. | small | added by the fixes |
| Unit.__init__ | Splits a sentence into the words that are compared. | small | see the function around it |
| replaced_too_early.stayed | Is this word in the answer more often than the other sentences explain? | small | see the function around it |
| can_be_the_answer.is_still_there | Is a sentence that was taken back still in the answer? | small | see the function around it |
| can_be_the_answer.explains | Tries what each command can take back until one choice explains the answer. It stops after a fixed number of tries. | small | see the function around it |
| kind_by_words | The same, judged by the words of the sentence alone. | small | added by the fixes |
| is_long | Long dictations have their own record of failures, because they take longer. | small | added by the fixes |
| as_sentence | Capital letter and full stop for a message. | small | added by the fixes |
| Pool._usable | Is this worker alive, and did it start after the last sign-in change? | small | added by the fixes |
| Pool._drop_unusable | Stops the workers that can no longer answer. | small | added by the fixes |
| Record.worked | A good answer ends the pause. | small | added by the fixes |
| Model._record | The record for a short or a long dictation. | small | added by the fixes |
| not_ready | Sorts the workers that said they are ready to the front. | small | added by the fixes |
| Pool._give_back | Keep a worker that was still starting. | small | added by the fixes |
| Pool._renew | After "signed out": a command may read the sign-in only when it starts, so when the model is asked again, the worker has to be newer. | small | added by the fixes |
| Record | What the last failures of a model say about the next dictation. | small | added by the fixes |
| takes_everything_back | Is "scratch that" the last thing said, after a pause and with at most one sentence before it? | small | added by the fixes |
| sentences | The sentences, split where the rules see a full stop ("Dr. | small | added by the fixes |
| stem | "order", "orders" and "ordered" are the same word here, "Joanna" and "Joanne" are not. | small | added by the fixes |
| compared_words | The words of a text in the form in which the dictation and the answer are compared. | small | added by the fixes |
| weight | How much a word shows about where it comes from: little, much, or most for a number. | small | added by the fixes |
| telling_words | The words and numbers that show which sentence they come from. | small | added by the fixes |
| kind_of_remark | Is this about the words before it, so that a command reaches past it: "yes", "no" or "maybe"? | small | added by the fixes |
| is_about_the_words | Is what follows a command only about the words that go, as in "Cut that, that sounds rude."? | small | added by the fixes |
| says_the_opposite | "That's not Ben" after "Ben is coming". | small | added by the fixes |
| is_a_sentence | Can it stand alone? | small | added by the fixes |
| only_its_last_clause_went | "The sofa arrived and the lamp is broken": may be only the lamp is taken back. | small | added by the fixes |
| is_repaired | Is the sentence in the answer with the new words exactly where the old ones were? | small | added by the fixes |
| has_number | Is one of the words a number? | small | added by the fixes |
| same_places | Where the old sentence has a phrase like the new one: "for four" for "for five", and not "at seven". | small | added by the fixes |
| replaced_too_early | "Lunch on Monday and dinner on Tuesday, scratch that, Wednesday" means the dinner: did the lunch move instead? | small | added by the fixes |
| names_in | The words with a capital, also the first one when there are others. | small | added by the fixes |
| Unit | A sentence of the dictation, or the part of one that a command in it leaves. | small | added by the fixes |
| segments | The parts of a sentence between the words that correct it. | small | added by the fixes |
| main_words | The words that a correction or its answer can't lose. | small | added by the fixes |
| drops_an_item | Would the new words take the place of more than the last item of a list? | small | added by the fixes |
| denies_only | Does every "not" of the old words stand before a word that is said again? | small | added by the fixes |
| may_go | May a correction replace old[start:end] with the new words? | small | added by the fixes |
| stands_corrected | Is a corrected sentence in the answer as the old one with the new words in the place of some of its words? | small | added by the fixes |
| is_corrected | Does the answer hold the corrected sentence: all of the last part, and of the parts before no less than the correction replaces? | small | added by the fixes |
| times | The days, and the numbers in "at 6" and "by 5". | small | added by the fixes |
| replaced_end | What "at the office" replaces in "at the main station": all from the last such word on. | small | added by the fixes |
| that_counts | The part of a sentence that holds after its corrections. | small | added by the fixes |
| lost_a_small_word | Is a "not", "half" or "only" missing that turns the meaning around? | small | added by the fixes |
| answer_parts | The numbers inside the numbers: "130/80" counts as 13080 and holds 130 and 80. | small | added by the fixes |
| align | Find out which units are in the answer: the choice that explains most of its words. | small | added by the fixes |
| how_many | The numbers of sentences that a command can take back. | small | added by the fixes |
| split_at_commands | The dictation as Units, and for each command (match, match with what follows "never mind", Unit, is it a request). | small | added by the fixes |
| reached | The groups of units that a command after `stack` can take back when it takes `count` sentences. | small | added by the fixes |
| lost_the_last_words | Is all of a sentence there but its last words, as after "remove the last two words"? | small | added by the fixes |
| lost_the_last_items | The same for the items of a list in a sentence, or None if there is no list. | small | added by the fixes |
| as_said | The answer with names split where the dictation splits them: "Rabbit MQ" for "RabbitMQ". | small | added by the fixes |
| can_be_the_answer | Do the commands in the dictation explain everything that is not in the answer, and did they take something along? | small | added by the fixes |
| lost_something | Is something missing from the answer that nothing in the dictation takes back or says again? | small | added by the fixes |
| read_hex_file | One of the files in which Hex keeps its state, or {} when it is missing or odd, which Hex treats alike. | small | added by the fixes |
| approval_is_missing | Does Hex wait until the person allows its config to run Open Mic? | small | added by the fixes |
| watch_approval | Tell the person when Hex waits for their approval, and again as long as it does. | small | added by the fixes |

### `templates/hex.config.ts`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| constants (run, SERVICE, TOKEN, RULES_FILE, limits, lastNotice) | Installer values, time limits and notice state. | 9 s overall limit | HC1 |
| wait | Promise delay. | none | none |
| viaService | Posts text to the service and extracts the final block. | at most 3.5 s | HC1, HC6, SVM1 |
| viaRules | Runs the local rules when the service fails. | new Python process, at most 3 s | HC3, MS2, MS3 |
| tellServiceIsDown | Shows one notification per 10 minutes. | osascript run | HC5 |
| defineHexConfig open-mic settings | Registers the transformation with name and timeout. | none | HC8, MS4 |
| transform | Uses the service, else local rules; skips blank text. | holds Hex's transform until done; failure path adds up to 1 s | HC1, HC3, HC5 |

### `bench/benchmark.py`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| constants (ROOT, PARAGRAPH, TEXTS) | Repository path and benchmark inputs. | none | none |
| FAKE_CLAUDE, FAKE_CODEX, FAKE_HEX | Stand-in commands with fixed start and answer delays. | sleeps imitate real models | none |
| bench_rules | Times rule loading and cleaning in CPU time. | worst best-case here: 32 ms for 3,000 words | none |
| bench_service.claude | Switches the stand-in's mode. | none | none |
| bench_service.send | Sends one dictation and returns time and source. | 60 s request limit | none |
| __main__ block | Parses arguments and runs rules and both service benchmarks. | service part runs twice | none |
| Service.__init__ | Starts the service in a folder of its own with stand-ins for the models. | small | see the function around it |
| Service.__enter__ | Lets the benchmark use the service in a with block. | small | see the function around it |
| Service.__exit__ | Stops the service and deletes its folder. | small | see the function around it |
| Service.write | Writes one stand-in file. | small | added by the fixes |
| show | The results on one line. | small | added by the fixes |
| bench_healthy | Start time, rules requests, and flagged requests one after another and two at once. | small | added by the fixes |
| Service | The service of `src` in a folder of its own, with stand-ins for the commands it uses. | small | added by the fixes |
| bench_outage | Each outage gets a service that has not seen a failure yet. | small | added by the fixes |

### `install.sh`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Constants (paths, label, job, plist, log, program files) | Fixed locations and the list of files to copy. | none | INS-11, INS-13 |
| say_step / warn / fail | Print progress, warnings and errors. | none | none |
| Argument loop | Handle --no-service and help; refuse anything else. | none | INS-7 |
| System checks and OPEN_MIC_DIR guard | Require macOS and Python; allow another folder only without the service. | one Python start | INS-13 |
| absolute | Make a path absolute without resolving links. | none | INS-14 |
| valid_port | Accept ports 1024 to 65535. | none | INS-14 |
| Port selection block | Use the given port, else the installed one, else 47821. | none | INS-15 |
| Find claude | Locate the claude command and check it is a program. | none | INS-14, INS-M1 |
| Find codex | Locate optional codex and keep an earlier 'off' choice. | none | INS-6 |
| Find node | Record node's folder for the service PATH. | none | INS-16 |
| Find hex | Locate the hex command or app binary. | none | INS-5 |
| on_exit and traps | Undo a failed install and delete the scratch folder. | none | INS-8 |
| read_hex | Save Hex's default mode and modes; fail if unreadable. | two hex calls and one Python start | INS-5, INS-18 |
| hex_settings (with setting, steps) | Answer: custom ids, add open-mic first, modes without it, AI rewrite on. | one Python start per question | INS-1, INS-17, INS-18, INS-M2 |
| Hex must answer gate | Stop a full install before changes if Hex is silent. | none | INS-5 |
| hash_of / is_open_mics / is_edited | Tell whose config it is and whether it was edited. | none | INS-3 |
| provided_by_the_user and LOST/MISSING check | Stop if replacing the config would break selected transformations. | skipped when Hex cannot be read | INS-1, INS-2, INS-3 |
| job_is_loaded | Ask launchd whether the job exists. | none | INS-9 |
| port_is_free and first port check | Refuse a port another program holds. | one Python start, up to 1 s | INS-8, INS-10, INS-M3 |
| Rules test gate | Run the rules tests before copying anything. | about 1.2 s (74 tests) | none |
| stop_job | Boot out the job and wait until it is gone. | up to 10 s; returns success even if still loaded | INS-9 |
| start_job | Bootstrap the job, up to five tries. | up to 4 s of waiting | INS-9 |
| undo | Put back old program files, plist and job. | runs stop_job and start_job | INS-8, INS-9 |
| Copy files block | Back up and copy program files; keep the user's word list. | none | INS-8, INS-11 |
| Token block | Create the private token once. | one Python start on first install | none |
| render (with fill) | Fill a template with escaped values and write it atomically, private. | one Python start per file | INS-14 |
| ask | Post text to the local service with a time limit. | bounded by the given limit | INS-10, INS-M3 |
| Service start block | Stop old job, recheck port, write plist, start, wait for the exact reply. | port wait up to 5 s; readiness up to 30 s | INS-8, INS-9, INS-10, INS-M3 |
| Hex config write block | Back up user or edited configs and write the new one last. | none | INS-1, INS-2, INS-3, INS-8, INS-15 |
| Turn on in Hex block | Add open-mic to the default mode. | repeats read_hex | INS-5, INS-M2 |
| Model check block | Report whether Claude or Codex answered. | up to about 35 s when no model answers | INS-6 |
| Closing messages | Warnings, unused modes, test sentences and approval step. | two Python starts | INS-6, INS-17, INS-19 |
| was_written_last | Is this config exactly what the last install wrote? | small | added by the fixes |
| port_gets_free | Waits up to 5 seconds for a stopped program to release the port. | small | added by the fixes |
| exists | Also true for a link whose target is gone. | small | added by the fixes |
| needs_approval | Remembers that Hex will ask, so the last message says so. | small | added by the fixes |
| claude_has_started | Waits for the log line that says Claude is ready or did not start. | small | added by the fixes |
| installed | Reads a choice of the installed service, so an update keeps it. | small | added by the fixes |
| approval_step | The text of the approval step in Hex. | small | added by the fixes |
| only_lines_were_added | Does the installed config still hold every line of the new one? | small | added by the fixes |
| is_program | Is this a file that can be run? | small | added by the fixes |

### `uninstall.sh`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Argument loop | Show help or refuse unknown arguments. | none | INS-7 |
| Constants and scratch folder | Paths, flags and a temporary folder removed on exit. | none | none |
| plist_value | Read a setting of the installed service. | none | INS-13 |
| Folder and hex detection | Pick the file folder and the hex command. | none | INS-13 |
| without_open_mic | Return a setting with open-mic removed. | one Python start per setting | INS-M4 |
| Hex settings removal loop | Remove open-mic from the default and other modes; note failures. | up to four hex calls | INS-4, INS-M4 |
| Service removal block | Boot out the job, wait, delete plist, log and Codex cache. | up to 10 s | INS-20 |
| remove | Delete files and note that something was there. | none | INS-20 |
| restore_newest_backup | Put back the newest earlier config. | none | INS-2 |
| File removal and closing message | Save edited config, delete own files, list kept files, warn about Hex. | none | INS-3, INS-4, INS-13, INS-20 |
| exists | Also true for a link whose target is gone. | small | added by the fixes |

### `templates/launchd.plist`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Job definition | Run the service at login, restart it, pass settings, send errors to the log. | restarts every 10 s if the service keeps failing | INS-8, INS-16, INS-M1 |

### `.github/workflows/test.yml`

| Function | What it does | Cost or bottleneck | Problems found |
| --- | --- | --- | --- |
| Triggers and permissions | Run on pushes to main and pull requests, read-only. | none | none |
| test job | Syntax-check scripts, run all tests and the rules benchmark on macOS. | 40 min limit; test_install alone took 117 s locally; the CI needs about 15 min | INS-22 |
