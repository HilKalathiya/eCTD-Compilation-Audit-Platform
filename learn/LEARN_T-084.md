# LEARN T-084 - the guard now has a "yes list", not a "no list"
Built: The command guard now lets through only commands on a short approved list. Anything else is refused with a reason.
It also protects the main folder from any worktree (a side copy of the repo), and watches the PowerShell tool too.
Why this way: A "no list" (blocklist) always misses the next trick: 3 of my 20 slipped through. A "yes list" (allowlist) cannot be dodged by a new trick; at worst it blocks something harmless and we add it on purpose.
We did NOT keep patching the no list, because every patch is one guess about what a clever command might do next.
New words: allowlist = only these are allowed; blocklist = only these are forbidden; worktree = a second checkout of the same repo; fail closed = if unsure, say no.
Look at: tools/bash_guard.py - the SIMPLE set and check_program(): each allowed program is one short rule.
Try it: echo '{"tool_input":{"command":"git checkout -- STATE.md"}}' | python tools/bash_guard.py - prints BLOCKED ... git checkout is not on the allowed list.
Remember: a short list of what is allowed is safer than a long list of what is forbidden.
