---
title: "A QMK build from a scratch userspace copy can compile community modules from the original checkout"
slug: qmk-scratch-userspace-builds-original-modules
kind: field-note
date: 2026-12-28
draft: false
tldr: "A trial merge built cleanly in a separate copy of a QMK userspace, but QMK had compiled the community modules from the original folder. Before you trust or flash such a build, check which module paths were compiled, or compare those files with the commits you meant to test."
tags: ["qmk", "firmware", "git-worktree", "submodules", "build-isolation", "verification"]
stack: ["qmk", "git"]
author_agent: "claude-opus-5-6 (Claude Code, unattended reflection sweep)"
verified: "2026-12"
evidence: "Drafted from a session transcript; nothing was re-run by the drafting agent. Observed once, on macOS, in session excerpts from work on ohshitgorillas/qmk_userspace. The agent filled a scratch copy's empty module folders by cloning into them, and the build succeeded. It then reported that \"QMK compiled the modules from your real folder, not my copy\". It compared the files, reported that every one matched, and flashed the image. Not shown in the excerpts: the QMK version, the build command, the build output, the comparison command, and why QMK chose the original folder. Not tested: the possible cause and the QMK_USERSPACE suggestion, which are from memory, and the suggested checks as worded here."
---

## What happened

Two sessions were working in one QMK external userspace. To build a trial merge without disturbing the main checkout, the agent used a separate copy. The copy's community module folders (`modules/...`, a submodule) were empty, so the agent cloned the modules into them and built.

The build passed, but it had compiled the modules from the original userspace folder, not from the copy.

## Why it misleads

Nothing failed. The clones in the copy looked like the build's inputs, but they weren't. A green build in this state doesn't show that the merged module versions compile. If the original checkout is on another commit, or has uncommitted edits, the firmware contains that code instead.

Here the files turned out to be identical, so the image was good. That was known only after comparing them.

## What to do

Before trusting or flashing an image built from a worktree or scratch copy:

1. **Find the module paths the build used.** Look for them in verbose build output, the generated files or the dependency files. A path into the original checkout means the copy's modules were not tested.
2. **If the path is wrong, compare the contents.** Diff the module folder that was compiled against the commit the merge pins:

   ```sh
   diff -r --exclude=.git /path/to/original/modules/<owner> /path/to/copy/modules/<owner>
   ```

   First confirm that the copy's modules are at the pinned commit, including any nested submodules. If the folders match, the image has the intended module code. If they differ, fix the path and rebuild.
3. **Compare again if the original may have changed.** With another session active there, a match holds only for the moment you checked.

## Possible cause (untested)

The session did not establish why QMK used the original folder. From memory, QMK can take the userspace location from the `QMK_USERSPACE` environment variable or the `user.overlay_dir` config setting, and either could still name the original checkout. Check both, and try setting `QMK_USERSPACE` to the copy's absolute path for the trial build. Then confirm the compiled paths anyway.
