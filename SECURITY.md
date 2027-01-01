# Security

This app lets a language model read files and run commands on your computer, so safety matters a lot here.

## Report a problem

**Please do not write about a security hole in a public issue.**

1. Open the [Security tab](https://github.com/Arpit104147/harnassLLM/security) of this repository.
2. Choose **Report a vulnerability** and describe the problem.

If you do not see that button, open an issue that only says you found a security problem, without any details. The maintainer will then offer a private way to talk.

It helps to know the version or commit, the steps to reproduce it, and what an attacker could do with it.

## Which version is supported

Fixes go into the newest version on the `main` branch.

## How the app protects you

- **The server** listens only on your own computer, needs a password that is new at every start, and refuses requests that were sent to another host name.
- **The built-in engine** gets a random port and a random key, and it stops together with the app.
- **Commands** ask first unless they only read. Known commands that could destroy your system are always blocked, but no such list is complete, so read what you approve.
- **Files** outside the project, and files that often hold passwords or keys, need your permission.
- **Edits** are shown before they happen, unless you choose Accept edits or Full access. They can always be undone.
- **Extra tools (MCP servers)** that you add are asked about before each use, except with Full access or after you chose Always allow. They are programs with your own rights.
- **Web search** is off until you switch it on, and pages on your own computer or home network are refused.
- **Web pages that a model builds** are opened in a hidden browser with an empty profile. It never sees yours, with your cookies and passwords. All that a page asks for goes through a small gate in the app, which lets it reach the files of the project and the servers of its chat on this computer, and refuses and notes everything else. The browser keeps its own walls (its sandbox) around each page, and the app never starts it without them. <!-- browser upgrade, release 1 -->
- **The app's own browser** is only downloaded when you press the button. It is the headless shell of Chromium from Google's server for Chrome for Testing. Google publishes no checksums for these files, so the app brings its own, taken once for each version, and uses a download only if it is exactly that file. The browser does not update itself: a newer one comes with a newer version of the app. <!-- browser upgrade, release 1 -->
- **Model files** are only read. Their chat templates run in a sandbox.
- **Python that a model writes for your tables** is locked in by Linux itself (Landlock and seccomp, from Linux 6.2 on Intel and AMD): it sees a copy of the table, has no network, and cannot start programs or change files. Other systems cannot do that, so the app shows the code and asks before each run. Versions 0.4.9 to 0.6.4 did neither.
- **Updates** are only installed when you press the button, and only if the file is exactly the one published in this repository. For the `.deb`, your system asks for your password every time, and the small program that then runs as root ([`installer/install-update`](installer/install-update)) checks the file once more against the checksums on GitHub.

## Verifying release provenance

Official `.deb` and `.AppImage` builds created on `main` include GitHub Sigstore build provenance attestations. With the GitHub CLI installed, you can verify a downloaded installer before installing it:

```bash
gh attestation verify harnassLLM_0.9.4_amd64.deb --owner Arpit104147
```

## What to keep in mind

- **Full access** runs commands without asking. Use it only for projects and models you trust.
- **Accept edits** lets the model change files and run the project's tests. So code that nobody has looked at yet can run.
- A model can be fooled by text it reads, for example on a website or in a file. Read what you approve.
- Skills, rules, and the `AGENTS.md` or `CLAUDE.md` in a project folder are text for the model. They cannot change its permissions, but look at them before you work in a project from someone else.
- A server of your own or from another program sees your chats. Only the built-in engine is under this app's control.
