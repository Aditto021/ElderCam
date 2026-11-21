# ElderCam handoff for Codex

I'm 13 and new to coding. I'm using a MacBook Air. Use short instructions, one step at a time, with exact commands and what success looks like. If you can safely do a step in my project folder, do it and explain what you did.

## Setup so far

- Git works. Terminal reported `git version 2.50.1 (Apple Git-155)`.
- VS Code and GitHub Desktop are installed.
- Python works. `python3.15 --version` returned `Python 3.15.2`. Use that version first. Check dependencies before suggesting another Python installation.
- GitHub account creation and GitHub Desktop sign-in are unconfirmed.
- I was asked to create an `ElderCam` folder in Documents and open it in VS Code, but I haven't confirmed that I did.

## Start here

Check whether the folder exists in the workspace I opened. If it exists, use it. If it doesn't, guide me to create and open it. Next, create a project-only Python environment with `python3.15 -m venv .venv`. Verify it using `.venv/bin/python --version`. Before installing video tools, check that OpenCV and its dependencies have compatible builds for my Mac and Python version.

## First milestone

Build a small Python program that reads a local sample video and reports when it detects motion. Use a generated clip with a still section and a moving shape so we can check when motion should appear. Test the program on that clip and show me how to run it from VS Code. Keep the first version local and use it as a motion demo.

## GitHub and camera privacy

- I can build and test locally before signing in to GitHub. GitHub requires users to be at least 13, and local rules may set a higher age. Ask me to check eligibility with a parent or guardian before account setup.
- When we publish, use a private repository and keep only code and safe sample assets in Git. Add `.venv/`, `.env`, and folders for personal footage and recordings to `.gitignore` before committing. Keep passwords, API tokens, and RTSP URLs containing credentials out of Git and chat.
- After the local demo works, try a camera I have permission to use on the local network. Get consent from everyone who may be recorded before testing with live footage.

Previous conversation: [ElderCam Project](chatgpt-conversation://6af834a9-5840-83e8-b0a4-b767fadfb3bb)
