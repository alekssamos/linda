# Contributing to Linda

People use the code on `main` as their everyday screen reader. A useful contribution can be a short set of steps that reproduces a problem, a test on a desktop we don't have, a correction to the instructions or a code change.

## Before you start

Search [open and closed issues](https://github.com/getlinda/linda/issues?q=is%3Aissue), [pull requests](https://github.com/getlinda/linda/pulls?q=is%3Apr) and [branches](https://github.com/getlinda/linda/branches). Check the latest `main`. If someone is working on the same thing, ask in that discussion where you can help. A branch name alone won't tell you whether the work is still active.

**Small, focused fixes are welcome directly.** Examples include a wrong command in the README, a reproducible bug in a control or a regression test for an existing issue.

**For larger changes, agree on the approach with a maintainer before you start coding.** We coordinate these areas in advance.

* Distribution packages, installers, package repositories and updates.
* Build infrastructure, CI and release workflows.
* Changes to the architecture or the way Linux support fits into NVDA.
* Substantial changes to code shared with upstream NVDA.

For native packages, [join the packaging discussion in #232](https://github.com/getlinda/linda/issues/232). The maintainers are already working on this. We especially need people who can test installation, speech, keyboard access, braille, upgrades and removal on their own distributions.

For other large changes, use an existing issue or [open one](https://github.com/getlinda/linda/issues/new). Explain the problem, who it affects, what you would change and how you would test it. Wait for a maintainer to agree on the scope. Opening an issue alone doesn't reserve the work. We may close a PR that duplicates ongoing work or takes the project in a direction we haven't agreed to maintain.

## Report a problem

Linda does not and will not officially support Windows add-ons, third-party synthesizer add-ons or third-party voice packages. Report compatibility problems to the developer of the add-on or package. If you can reproduce the problem in Linda itself, for example with add-ons disabled and the built-in eSpeak NG synthesizer, we'd like to hear about it.

[Open a Linda issue](https://github.com/getlinda/linda/issues/new) and include as many of these details as you can.

* What you did, starting from a point somebody else can reproduce.
* What Linda said or did, and what you expected instead. For speech issues, a short example of the exact announcement helps.
* The application and its version, your distribution and desktop versions, and whether you use X11 or Wayland. Run `linda --session-report` if you're unsure.
* How you installed Linda, its version or commit if known, and the last working version if this is a regression.

For a keyboard problem, mention your layout and which key you use as the Linda key. For braille, include the display, driver and table. Use invented text in examples.

**Read any log before sharing it.** Linda normally writes to `~/.local/state/linda/nvda.log`. At the default log level it records neither keystrokes nor speech. At input/output or debug level, including with `--debug-logging`, NVDA's speech log can contain text from documents, messages, file names and characters spoken by typing echo. Reproduce the problem with harmless data and share only the relevant, redacted lines. If you can't share a log safely, describe the problem without it.

If Linda pauses for a second or longer with debug logging enabled, look for `Main thread sample after` in the log. The lines below it show where Linda was working, starting with the innermost Python call. For a stall report, include the time, the duration and those code locations. Leave out the surrounding speech log.

## Prepare a change

* Start from current `main` and rebase just before opening the PR. Check whether the problem still occurs.
* Give each PR one purpose. If a packaging test uncovers a browser bug, send the browser fix separately so we can test and review it on its own.
* Keep Linux platform code in [source/linuxPlatform](source/linuxPlatform/). Keep changes to shared NVDA files small and explain why they are needed.
* Follow the existing Python style, including tabs for indentation. Run Ruff through Meson's lint suite.
* For native Linux work, follow the [C++ guidelines](docs/cpp-guidelines.md) on ownership, interface compatibility and testing.
* **Never add logging of key presses, key names, key codes or typed characters at any log level.** Leave NVDA's own speech debug logging as upstream provides it.

### Using AI tools

You can use AI to help you contribute. You are responsible for the change you submit. Review the whole diff, including generated files, tests and workflow changes. Be ready to explain your choices, reproduce the problem, and address review feedback.

Tell us which checks you ran, where you ran them and what remains untested. If you have a proposed solution you can't yet verify, share it in the issue so others can help test it.

### Build and test

Follow the [build and test instructions](docs/building.md#build-from-a-checkout) to configure the Meson build directory once. From the repository root, rebuild after native changes and run lint.

```sh
nix develop . -c meson compile -C build
nix develop . -c meson test -C build --suite lint
```

Add a regression test under [tests/linux](tests/linux/) or alongside the relevant [native component](engine/) where possible. For a bug fix, check that the test fails before the fix and passes afterwards.

Run desktop tests in `tests/linux/rig`. It gives Linda its own display, buses and audio so the test leaves your desktop and screen reader alone. This command runs the X11 startup tests.

```sh
LINDA_RIG_WM=marco nix develop . -c bash -c 'meson devenv -C build --workdir "$PWD" tests/linux/rig python3 -m pytest -q tests/linux/test_boot.py'
```

Run heavy desktop and browser suites one at a time. See [the test commands by area](AGENTS.md#common-targeted-suites) for Wayland, browsers, terminals and other components.

## Open a pull request

Link the issue or agreed proposal. Explain what changes for the user, why you chose this approach and how a reviewer can check it. Include the test results and limitations, distinguishing real hardware, virtual machines and the test rig. If a test failed or was skipped, say so.

Linda and contributions to it are distributed under [NVDA's licence](copying.txt).
