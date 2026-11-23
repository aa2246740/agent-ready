# License scope

Copyright 2026 aa2246740 and contributors.

On this branch (v2), the code and documentation are original to Agent Ready and
are licensed under the Apache License, Version 2.0, in [LICENSE](LICENSE).

The v1 files that contained extracted upstream text or adapted upstream
instructions were removed from this branch before the first v2 code commit:

- `agent_readiness/data/rules.json`
- `agent_readiness/prompts.py`
- `skills/agent-readiness/SKILL.md`
- `skills/readiness-report/SKILL.md`
- `skills/readiness-fix/SKILL.md`
- `tests/test_prompts.py`

`tests/test_clean_room.py` fails if any of them, or their content, reappears.
Those files still exist on the main branch and in Git history, where the
exclusions stated in that branch's LICENSE-SCOPE.md and NOTICE.md continue to
apply. Removing them here does not grant any license to that material.

When redistributing covered project code, retain LICENSE and the applicable
copyright and attribution notices, and comply with Apache-2.0.
