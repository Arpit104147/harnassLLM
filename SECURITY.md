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
- **Commands** ask first unless they only read. Commands that could destroy your system are always blocked.
- **Files** outside the project, and files that often hold passwords or keys, need your permission.
- **Edits** are shown before they happen and can be undone.
- **Model files** are only read. Their chat templates run in a sandbox.

## What to keep in mind

- **Full access** runs commands without asking. Use it only for projects and models you trust.
- A model can be fooled by text it reads, for example on a website or in a file. Read what you approve.
- Skills and rules in a project folder are instructions for the model. Look at them before you work in a project from someone else.
- A server of your own or from another program sees your chats. Only the built-in engine is under this app's control.
