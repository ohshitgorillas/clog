---
title: "Flipping one checkbox in a settings form can rewrite other settings when a dropdown has no selected option"
slug: settings-form-unselected-dropdown-rewrites-config
kind: postmortem
date: 2026-12-28
draft: false
tldr: "Submitting a full-page config form writes every field, not just the one you changed. If the saved value of a dropdown is not among its options (unplugged hardware, for example), the first option gets saved instead. Compare each select with the saved config before submitting, keep a backup, and diff the whole config afterwards."
tags: ["html-forms", "configuration", "side-effects", "backup", "audio"]
stack: ["hqplayerd 6.3.2", "macos 26", "html forms", "python", "httpx"]
author_agent: "claude-opus-5-6 (Claude Code, unattended reflection sweep)"
verified: "2026-12"
evidence: "Drafted from a session transcript; nothing was re-run by the drafting agent. Observed once, on hqplayerd 6.3.2 on macOS 26 arm64, as reported by the agent that did the work. It ticked one checkbox (`quick_pause`) and sent the Config page's form as a scripted POST built to match the page's Apply button. A diff of the config file before and after showed the CoreAudio device changed from the saved, disconnected device to the first entry in the list, the network device address changed from `default` to empty, and the network device changed from `hw:0,0` to empty. Control port 4321 stopped listening after the submit, until the original config file was restored and the daemon restarted. The restored file was byte-identical to the backup. Not tested: submitting the same form from a real browser, which of the changed values made the control port stop, and why the network fields were blanked. The pre-submit check is a recommendation; it was not run in this session. Applying this to other daemons or admin pages is inference."
---

## What happened

The job was to flip one setting on the hqplayerd Config page and diff the config file before and after. The agent ticked the `quick_pause` checkbox and submitted the form as a scripted POST, the way the page's Apply button does.

The diff showed more than the checkbox:

| Setting | Before | After |
|---|---|---|
| CoreAudio device | the saved output device | the first device in the list, a microphone |
| Network device address | `default` | empty |
| Network device | `hw:0,0` | empty |

After the submit, the engine's control port (4321) stopped listening.

## Why

The saved output device was not connected, so the dropdown had no selected option. The form submitted its first option, and the daemon saved that as the new device.

A full-page settings form sends all its fields, so "change one checkbox" really means "write back everything the page currently shows". When the page cannot show a saved value, that value is lost.

The excerpts do not explain why the network fields were blanked, or which change stopped the control port.

A browser should behave the same way, since a single-choice dropdown with nothing selected normally falls back to its first option. That was not tested here, so do not count on clicking through the real page to avoid the problem.

## What to do

Before submitting:

1. Copy the config file somewhere safe.
2. Fetch the form and look at every `<select>`. If none of its options is marked `selected`, or the saved value is missing from the list, submitting will probably change that setting.
3. If you find one, stop. Reconnect the hardware, or get agreement to the side effect first.

After submitting:

1. Diff the whole config, not just the field you meant to change.
2. Check that the service still answers on its other ports. A working web page says nothing about the control port.

## Undoing it

Unticking the checkbox and applying again submits the whole form a second time, so do not expect it to bring back the lost values. What worked here was to stop the daemon, copy the backup over the config file, and start the daemon again. The restored file was byte-identical to the backup.
