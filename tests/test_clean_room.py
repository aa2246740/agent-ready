"""Clean-room self-check (SPEC §10).

Fails if the removed v1 third-party files, a byte copy of the v1 rules file,
or the v1 rule-ID list come back. The signature identifiers are stored
reversed so this file never matches its own scan.
"""

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_PATHS = (
    "agent_readiness/data/rules.json",
    "agent_readiness/prompts.py",
    "skills/agent-readiness/SKILL.md",
    "skills/readiness-report/SKILL.md",
    "skills/readiness-fix/SKILL.md",
    "tests/test_prompts.py",
)

# SHA-256 of the removed v1 rules file.
FORBIDDEN_SHA256 = frozenset({"ed71a19ab3288d32f70744c0cc965360513450da434ad56adda27d50f5628a22"})

# Distinctive v1 rule IDs, reversed. Two or more in one file = the list is back.
_SIGNATURE_REVERSED = (
    "gifnoc_tnil",
    "noitceted_eno_sulp_n",
    "noitadilav_dm_stnega",
    "noitceted_galf_erutaef_daed",
    "noitatnemurtsni_scitylana_tcudorp",
    "enilepip_thgisni_ot_rorre",
    "ega_esaeler_nim",
    "elbannur_aq_evitcaretni",
    "elbannur_reniatnocved",
    "gnikcart_ecnamrofrep_dliub",
)
SIGNATURE_IDS = tuple(item[::-1] for item in _SIGNATURE_REVERSED)
SIGNATURE_THRESHOLD = 2

_SKIP_DIRS = {".git", "__pycache__", ".venv", "build", "dist", "node_modules"}


def repository_files(root):
    """Tracked plus untracked, non-ignored files; falls back to a walk without Git."""
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout
        names = [os.fsdecode(raw) for raw in listed.split(b"\0") if raw]
        return [root / name for name in sorted(set(names))]
    except (OSError, subprocess.CalledProcessError):
        found = []
        for current, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.endswith(".egg-info")]
            found.extend(Path(current) / name for name in files)
        return sorted(found)


def clean_room_problems(root, forbidden_paths=FORBIDDEN_PATHS, forbidden_sha256=FORBIDDEN_SHA256,
                        signature_ids=SIGNATURE_IDS):
    root = Path(root)
    problems = []
    for relative in forbidden_paths:
        if (root / relative).exists() or (root / relative).is_symlink():
            problems.append(f"forbidden path reappeared: {relative}")
    for path in repository_files(root):
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        relative = path.relative_to(root).as_posix()
        if hashlib.sha256(data).hexdigest() in forbidden_sha256:
            problems.append(f"file has the removed rules file hash: {relative}")
        text = data.decode("utf-8", "replace")
        hits = sorted({item for item in signature_ids if item in text})
        if len(hits) >= SIGNATURE_THRESHOLD:
            problems.append(f"v1 rule-ID list signature in {relative}: {', '.join(hits)}")
    return problems


class CleanRoomTest(unittest.TestCase):
    def test_repository_is_clean(self):
        self.assertEqual(clean_room_problems(ROOT), [])

    def test_checker_catches_each_kind(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Not a Git repository: exercises the walk fallback.
            (root / "skills/readiness-fix").mkdir(parents=True)
            (root / "skills/readiness-fix/SKILL.md").write_text("x", encoding="utf-8")
            payload = b"stand-in for the removed rules file"
            (root / "copy.json").write_bytes(payload)
            (root / "ids.py").write_text(
                "IDS = ['" + SIGNATURE_IDS[0] + "', '" + SIGNATURE_IDS[1] + "']\n", encoding="utf-8")
            (root / "one_id.py").write_text(SIGNATURE_IDS[0] + "\n", encoding="utf-8")
            problems = clean_room_problems(
                root, forbidden_sha256={hashlib.sha256(payload).hexdigest()})
        joined = "\n".join(problems)
        self.assertIn("forbidden path reappeared: skills/readiness-fix/SKILL.md", joined)
        self.assertIn("removed rules file hash: copy.json", joined)
        self.assertIn("signature in ids.py", joined)
        self.assertNotIn("one_id.py", joined)

    def test_signature_ids_are_not_stored_in_plain_text(self):
        own = Path(__file__).read_text(encoding="utf-8")
        for item in SIGNATURE_IDS:
            self.assertNotIn(item, own)


if __name__ == "__main__":
    unittest.main()
