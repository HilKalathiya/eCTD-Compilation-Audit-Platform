# LEARN T-083 - A guard at the door for shell file writes
Built: A small checker (tools/bash_guard.py) now looks at every shell command before it runs. If the command would write a file inside the project (not through the Edit/Write tools), it refuses and writes one line in the activity log.
Why this way: A check that runs afterwards finds the broken rule late. A check at the door stops it. We did NOT block all shell commands (too strict, tests and git need them) - the guard allows by default and refuses only known write routes.
New words: hook = a small program Claude Code runs automatically at a set moment; allowlist = the short list of places a write is always fine (like /tmp); exit code 2 = "refused" signal a hook sends back
Look at: tools/bash_guard.py - `check_segment` (one command piece at a time) and the lists in tests/test_bash_guard.py (BLOCKED / ALLOWED)
Try it: echo '{"tool_input":{"command":"echo x >> STATE.md"}}' | python tools/bash_guard.py; echo exit=$? - one BLOCKED line and exit=2
Remember: Say what is allowed in a short list, and refuse the rest at the door.
