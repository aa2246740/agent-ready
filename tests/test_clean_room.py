"""Clean-room self-check (SPEC §10).

Fails if the removed v1 third-party files come back: by path, by the exact
content hash of any of the six files, by three or more of their distinctive
lines (renamed or lightly edited copies), or by the v1 rule-ID list. The
signature identifiers are stored reversed so this file never matches its own
scan; the line fingerprints are truncated hashes, never text.
"""

import hashlib
import json
import os
import re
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

# SHA-256 of the six removed files as they were at commit bdb6f5e (main).
FORBIDDEN_SHA256 = frozenset({
    "ed71a19ab3288d32f70744c0cc965360513450da434ad56adda27d50f5628a22",  # agent_readiness/data/rules.json
    "61896e7bee95e9b8793bbd4b7665f0bb0b7aa2b5c362d9331e7c98c64a9e9326",  # agent_readiness/prompts.py
    "39fb56126b805ad01989117bed72310284d0d75f94d216e202cdee464c8e1be3",  # skills/agent-readiness/SKILL.md
    "037648bc7c58b9b5345435be67184c8d260563ae197adf564a823da37b19872d",  # skills/readiness-report/SKILL.md
    "daf3e60593105524ffbc6bd0465d9c3b1db9dfa5340da8d7e3e9645eee2987eb",  # skills/readiness-fix/SKILL.md
    "ab5a53891d38befe26564b3be8d07030e06f79b7db590e91c6f2a8e3a6a5bf05",  # tests/test_prompts.py
})
SOURCE_COMMIT = "bdb6f5e"
LINE_HASHES_FILE = ROOT / "tests" / "fixtures" / "clean_room_line_hashes.json"
LINE_THRESHOLD = 3


def _normalize(line):
    return re.sub(r"\s+", " ", line).strip()


def load_line_hashes():
    data = json.loads(LINE_HASHES_FILE.read_text(encoding="utf-8"))
    return data["min_length"], frozenset(data["hashes"])


def line_hits(text, min_length, hashes):
    found = set()
    for line in text.splitlines():
        normalized = _normalize(line)
        if len(normalized) >= min_length and hashlib.sha256(normalized.encode()).hexdigest()[:16] in hashes:
            found.add(normalized)
    return found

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
                        signature_ids=SIGNATURE_IDS, line_hashes=None):
    root = Path(root)
    min_length, hashes = line_hashes or load_line_hashes()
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
            problems.append(f"file has the hash of a removed v1 file: {relative}")
        text = data.decode("utf-8", "replace")
        if path.resolve() != LINE_HASHES_FILE.resolve():
            hits = line_hits(text, min_length, hashes)
            if len(hits) >= LINE_THRESHOLD:
                problems.append(f"{len(hits)} lines of removed v1 files in {relative}")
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
        self.assertIn("hash of a removed v1 file: copy.json", joined)
        self.assertIn("signature in ids.py", joined)
        self.assertNotIn("one_id.py", joined)

    def test_adv_renamed_old_prompts_are_caught(self):
        """Independent negative control: the real removed files, renamed or lightly edited."""
        originals = {}
        for relative in FORBIDDEN_PATHS[1:]:
            blob = subprocess.run(["git", "-C", str(ROOT), "show", f"{SOURCE_COMMIT}:{relative}"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            self.assertEqual(blob.returncode, 0, f"history object {SOURCE_COMMIT}:{relative} is required "
                                                 "(the clean-room control needs a full clone)")
            originals[relative] = blob.stdout
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, (relative, data) in enumerate(originals.items()):
                (root / f"renamed_{index}.txt").write_bytes(data)
                edited = data.decode("utf-8").splitlines()
                edited = ["# rewritten header"] + edited[1:]
                edited.insert(len(edited) // 2, "inserted line to change the hash")
                (root / f"edited_{index}.md").write_text("\n".join(edited), encoding="utf-8")
            problems = "\n".join(clean_room_problems(root, forbidden_paths=()))
        for index in range(len(originals)):
            self.assertIn(f"hash of a removed v1 file: renamed_{index}.txt", problems)
            self.assertIn(f"edited_{index}.md", problems)

    def test_signature_ids_are_not_stored_in_plain_text(self):
        own = Path(__file__).read_text(encoding="utf-8")
        for item in SIGNATURE_IDS:
            self.assertNotIn(item, own)


if __name__ == "__main__":
    unittest.main()
