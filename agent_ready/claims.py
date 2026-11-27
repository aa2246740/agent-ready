"""Unsourced conclusions in alignment records (SPEC §4.4, §7.5 item 4): a reminder, never a level or a gate.

Only the approved body (above the approval line) is read, only ordinary text lines (no code blocks, quotes,
headings or approval lines), and not the two parts that are not the agent's judgement (v0.8.6): the owner's
need (owner page item 1, "我理解的需求") and the stop conditions ("停手条件"). A line is cut into sentences
(`。！？；` `!?;`, `. `, table cells) and each sentence into clauses (`，：` `,:`). A clause is reported when it
carries a conclusion word, its own clause carries no hedge, the sentence does not start with or contain 待证 /
TBD, and the sentence names no source: in backticks a path (an extension, or a directory of the repository),
`文件#小节`, a commit id, a receipt id or a URL; outside backticks a Markdown link, a commit id, a receipt id or
a URL. English all / always / never count only in statements, not in imperatives or requirements (v0.8.6).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Set

from . import gitio
from .docs import approved_part, block_flags, heading_blocks, plain_lines

_CONCLUSION = re.compile(
    r"兼容|可行|可逆|稳定(?:低于|高于|小于|大于|不超过|在)|覆盖(?:了)?(?:全部|所有)|全部覆盖|全覆盖"
    r"|都能|均能|全部能|全都能|做得完|相互独立|互相独立|彼此独立|互不影响|本来(?:就)?(?:不)?成立"
    r"|一定|必然|肯定|完全|总是|永远|从不|从来不|不可能|零风险|无风险|没有风险|完整(?=\s*\d)"
    r"|(?<![A-Za-z0-9_-])(?:in)?compatible|(?<![A-Za-z0-9_-])(?:in)?feasible|(?<![A-Za-z0-9_-])(?:ir)?reversible"
    r"|(?<![A-Za-z0-9_-])(?:always|never|guaranteed?|guarantees|all|impossible|independent|fully|completely)"
    r"(?![A-Za-z0-9_-])", re.I)
_HEDGE = re.compile(r"估计|预计|假设|(?<!不)可能|(?<![A-Za-z0-9_-])(?:estimated?|estimates|expected|expect|assumed?"
                    r"|assuming|assumption|may|might|likely|probably|possibly|perhaps)(?![A-Za-z0-9_-])", re.I)
_PENDING = re.compile(r"待证|未证|(?<![A-Za-z0-9_-])(?:TBD|unverified|to be verified)(?![A-Za-z0-9_-])", re.I)
_HEAD_HEDGE = re.compile(
    r"^\s*(?:(?:[-*+]|\d{1,3}[.、)）])\s*)?(?:\*\*|__)?\s*"
    r"(?:估计|预计|假设|可能|estimated?|expected|assumed?|assumption)\s*(?:\*\*|__)?\s*[：:]\s*$", re.I)
_BACKTICK = re.compile(r"`([^`\n]+)`")
_EXTENSION = re.compile(r"[^/\s<>`]\.[A-Za-z][A-Za-z0-9]{0,7}$")
_LINE_SUFFIX = re.compile(r":\d+(?:[-–]\d+)?$")
_GLOB_SUFFIX = re.compile(r"(?:/\*\*?)+/?$|/+$")
_LINK = re.compile(r"\]\([^)\s]+\)")
_URL = re.compile(r"https?://\S+", re.I)
_COMMIT = re.compile(r"(?<![0-9A-Za-z])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z])")
_HEX_TOKEN = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])")
_RECEIPT = re.compile(r"(?<![0-9A-Za-z])[a-z]{1,4}-\d{8}T\d{6}Z-[0-9a-f]{8}(?![0-9A-Za-z])")
_SENTENCE = re.compile(r"[。！？；!?;|]|(?<![0-9])\.(?=\s|$)")  # `3. ` is a list number, not an end
_CLAUSE = re.compile(r"[，：,:]")
_COMMENT = re.compile(r"<!--.*?-->")
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]|$)")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}")
_LIST_MARK = re.compile(r"^(\s*)(?:[-*+]|\d{1,3}[.、)）])(?:\s+|(?=\S))")
_LABEL = r"(?:\*\*|__)?\s*"
_NEED_ITEM = re.compile(r"^(\s*)(?:(?:[-*+]|\d{1,3}[.、)）])\s*)?" + _LABEL + r"我理解的需求")
_STOP_ITEM = re.compile(r"^(\s*)(?:(?:[-*+]|\d{1,3}[.、)）])\s*)?" + _LABEL + r"停手条件")

# English all / always / never: statements only (v0.8.6).
_SOFT_WORDS = {"all", "always", "never"}
_LEAD = re.compile(r"^[\s>*_|+\-–—•]*(?:\d{1,3}[.、)）]\s*)?[\s*_]*")
_LEAD_ADVERBS = {"always", "never", "please", "just", "also", "then", "first", "now", "so", "and"}
_VERBS = set("""
abort accept acquire activate add adjust aggregate align allocate allow amend analyse analyze annotate append apply
approve archive ask assess assert assign attach audit authenticate authorize avoid back backup ban batch be bench
benchmark bind bisect block bootstrap build bump bundle cache calculate call cancel capture cat catalog check checkout
cherry-pick chmod choose cite clarify classify clean cleanup clear clone close collect combine commit compact compare
compile compress compute configure confirm connect consolidate constrain continue convert copy count cover create
deactivate debug declare decode decompress decrypt dedup deduplicate defer define delegate delete deliver demand deny
deploy deprecate dequeue derive describe deserialize destroy detach detect diagnose diff disable discard disconnect
discover dispatch display do document don't dont downgrade download draft drain drop dump edit emit enable encode
encrypt enforce enqueue ensure enumerate erase escalate escape evaluate evict examine exclude execute expand expire
explain export expose extract fetch fill filter find finish fix flag flatten flip flush fold follow forbid force fork
format forward freeze gather generate get give grant grep group guard halt handle harden hash heal hide hold honor
identify ignore implement import improve include index infer inform init initialize inject inline inspect install
insert interrupt invalidate investigate invoke isolate join keep kill label launch leave let let's limit link lint
list listen load locate lock log maintain make manage map mark mask match measure merge migrate minimize mirror
mitigate mock modify monitor mount move mute name negate normalize note notify obey observe omit open operate
optimize order output override overwrite pack package pad parse pass patch pause perform permit persist pick pin ping
pipe plan polish poll post postpone prefer prepare prepend preserve prevent print prioritize probe process profile
prohibit promote prompt protect prove provide provision proxy prune publish pull purge push put query queue quit quote
read rebalance rebase rebuild reboot receive recheck reconcile record recover redact redirect redo reduce refactor
reference refresh refuse register reject relax release reload remediate remember remind remove rename render reopen
repair repeat replace replay replicate report reproduce request require re-run rerun reserve reset resize resolve
respect restart restore restrict resume retain retire retry return reverse revert review revise revoke rewrite rollback
rotate route run sample sanitize save scale scan schedule scrub seal search seed select send separate serialize serve
set shard share ship show shrink shutdown sign silence simplify simulate skip sort spawn specify split squash stage
stamp start stash state stop store strip stub submit subscribe summarize suppress suspend swap sweep switch sync
synchronize tag take teardown tee tell terminate test thaw throttle tidy tighten time toggle touch trace track transfer
transform translate treat triage trigger trim truncate try tune turn typecheck unbind undo unescape unfreeze unify
unlink unload unlock unmount unpack unpublish unregister unseal unset unsubscribe unzip update upgrade upload upsert
use validate verify vacuum wait warn watch wipe wrap write zero zip
""".split())
_VERB_PREFIXES = ("re-", "re", "un-", "de-", "pre-", "cross-", "auto-", "over-")
_IMPERATIVE_OBJECTS = {
    "all", "every", "each", "any", "the", "a", "an", "this", "that", "these", "those",
    "both", "no", "not", "our", "your", "my", "its", "their", "only", "just",
    "up", "out", "off", "down", "back", "away",
}
_CLAUSE_TAKING_VERBS = {"ensure", "verify", "confirm", "prove", "assume", "expect", "guarantee", "remember"}
_RELATIVE_PRONOUNS = {"that", "which", "who", "whom", "whose"}
_CLAUSE_SUBORDINATORS = {
    "that", "which", "who", "whom", "whose", "what", "whatever", "whoever",
    "when", "whenever", "where", "wherever", "why", "how",
    "while", "whereas", "before", "after", "until", "unless",
    "because", "since", "if", "whether", "although", "though", "once", "as", "so",
}
_FINITE_AUX = {
    "is", "are", "was", "were", "am", "has", "have", "had", "does", "did",
    "will", "would", "can", "could", "may", "might",
    "isn't", "aren't", "wasn't", "weren't", "hasn't", "haven't", "hadn't",
    "doesn't", "didn't", "won't", "wouldn't", "can't", "couldn't",
}
_DO_AUX = {"do", "don't", "dont"}
_COORD = {"and", "or", "but"}
# Common English verbs that frequently head a relative clause inside a noun-phrase subject
# (e.g. "Audit logs that contain tokens never expire.") beyond the imperative verb table.
_REL_VERBS = {
    "add", "appear", "become", "belong", "benefit", "break", "burn", "carry", "catch", "cause",
    "change", "come", "contain", "cost", "depend", "differ", "exceed", "exist", "fail", "fall",
    "fill", "find", "go", "grow", "happen", "help", "hit", "hurt", "lack", "lie", "live", "lose",
    "matter", "mean", "miss", "need", "occur", "raise", "remain", "rise", "seem", "sit", "slow",
    "span", "speed", "spend", "stand", "stay", "succeed", "survive", "want", "waste", "win", "work",
}
# Unambiguously verbal 3rd-person singular predicates (not ordinary plural nouns) that mark a
# gerund-headed comma clause as an independent statement (`Run the suite, using all cores works.`,
# `Run the suite, using all available memory saves time.`, `Run the suite, checking all files finds bugs.`).
_PURE_VERBAL_PREDICATES = {
    "accepts", "adds", "affects", "allows", "appears", "applies", "avoids", "becomes", "belongs",
    "benefits", "burns", "carries", "catches", "causes", "confirms", "contains", "creates",
    "deletes", "depends", "detects", "differs", "disables", "eliminates", "emits", "enables",
    "enforces", "ensures", "exceeds", "excludes", "exists", "expires", "exposes", "fills", "finds",
    "follows", "forbids", "generates", "gives", "grows", "guarantees", "happens", "helps", "hurts",
    "ignores", "improves", "includes", "increases", "inherits", "lacks", "loses", "maintains",
    "matters", "means", "misses", "occurs", "omits", "persists", "preserves", "prevents",
    "produces", "protects", "proves", "provides", "raises", "receives", "reduces", "rejects",
    "remains", "remembers", "removes", "replaces", "requires", "retains", "rises", "saves",
    "scales", "seems", "sends", "slows", "solves", "speeds", "spends", "succeeds", "survives",
    "takes", "triggers", "validates", "verifies", "wastes", "wins", "works",
}
# 3rd-person singular verbs that also occur as plural nouns (`nightly runs`, `file changes`,
# `hash matches`, `line breaks`): treated as a gerund-clause predicate after a plural object noun
# (`including all unit tests passes`) or when followed by a non-preposition, non-adverb complement
# (`using all available memory breaks CI`).
_AFTER_PLURAL_PREDICATES = {
    "breaks", "changes", "costs", "drops", "fails", "holds", "keeps", "matches", "needs",
    "passes", "returns", "runs", "shows", "stays",
}
_MODIFIER_PREDICATES = _PURE_VERBAL_PREDICATES | _AFTER_PLURAL_PREDICATES
_POST_NOUN_PREPS = {
    "in", "on", "at", "of", "for", "from", "to", "with", "without", "by", "during", "after",
    "before", "across", "between", "within", "under", "over", "via", "per", "and", "or",
}
_POST_NOUN_ADVERBS = {
    "here", "there", "now", "then", "first", "last", "again", "too", "also", "alone", "together",
    "intact", "alive", "open", "closed", "clean", "ready", "empty", "valid", "active", "enabled",
    "disabled", "unchanged", "untouched", "only", "not",
    "yesterday", "today", "tonight", "tomorrow", "earlier", "later", "already", "soon",
    "forever", "overnight", "once", "twice",
}
_CATENATIVE_PAST = {
    "appeared", "attempted", "avoided", "began", "ceased", "continued", "delayed", "finished",
    "kept", "managed", "quit", "refused", "resumed", "risked", "seemed", "started", "stopped",
    "tended", "tried",
}
_CATENATIVE_PRESENT = {
    "appear", "appears", "attempt", "attempts", "avoid", "avoids", "begin", "begins", "cease",
    "ceases", "continue", "continues", "delay", "delays", "fail", "fails", "finish", "finishes",
    "keep", "keeps", "manage", "manages", "quit", "quits", "refuse", "refuses", "resume",
    "resumes", "risk", "risks", "seem", "seems", "start", "starts", "stop", "stops", "tend",
    "tends", "try", "tries",
}
# Pure adjectives (never finite verbs) that can form postnominal modifiers after `always`/`never`
# (`entries always available for triage`, `entries always visible in UI`).
_POSTNOMINAL_ADJS = {
    "able", "absent", "accessible", "accurate", "active", "alive", "applicable", "available",
    "busy", "capable", "consistent", "current", "dead", "due", "eligible", "equal", "equivalent",
    "false", "fresh", "full", "identical", "intact", "local", "mandatory", "new", "old",
    "optional", "portable", "private", "prone", "public", "readable", "ready", "relevant",
    "remote", "safe", "stable", "true", "unable", "unchanged", "untouched", "valid", "visible",
    "vulnerable", "writable",
}
# Base + 3sg English verbs that are unambiguously verbal (not ordinary noun modifiers like
# `build`/`test`/`log`/`cache`/`check`) and mark a finite main-clause predicate after a subject
# noun phrase or its relative clause (`Audit logs that contain tokens retain all events.`).
_PURE_FINITE_VERBS = _PURE_VERBAL_PREDICATES | {
    "accept", "affect", "allow", "appear", "apply", "avoid", "become", "belong", "capture",
    "captures", "carry", "cause", "collect", "collects", "confirm", "contain", "crash", "create", "delete",
    "depend", "describe", "describes", "detect", "differ", "disable", "discard", "discards",
    "eliminate", "emit", "enable", "encode", "encodes", "encrypt", "encrypts", "enforce", "ensure",
    "evaluate", "evaluates", "exceed", "exclude", "execute", "executes", "exist", "expire",
    "explain", "explains", "expose", "extract", "extracts", "fail", "follow", "forbid", "gather", "gathers",
    "generate", "give", "guarantee", "happen", "identify", "identifies", "ignore", "improve",
    "include", "increase", "inherit", "inspect", "inspects", "invoke", "invokes", "keep", "lack",
    "lose", "maintain", "mean", "modify", "modifies", "notify", "notifies", "observe", "observes",
    "occur", "omit", "parse", "parses", "perform", "performs", "persist", "preserve", "prevent",
    "produce", "protect", "prove", "provide", "publish", "publishes", "receive", "recover",
    "recovers", "redact", "redacts", "reduce", "register", "registers", "reject", "remain",
    "remember", "remove", "render", "renders", "replace", "require", "resolve", "resolves",
    "restore", "restores", "restrict", "restricts", "retain", "retry", "retries", "revert",
    "reverts", "revoke", "revokes", "rewrite", "rewrites", "rotate", "rotates", "sanitize",
    "sanitizes", "save", "seem", "send", "serialize", "serializes", "simplify", "simplifies",
    "solve", "specify", "specifies", "submit", "submits", "succeed", "summarize", "summarizes",
    "suppress", "suppresses", "survive", "suspend", "suspends", "take", "terminate", "terminates",
    "transform", "transforms", "truncate", "truncates", "validate", "verify", "violate", "violates",
    "work",
}
_OBJECT_TAKING_PREDICATES = {
    "break", "breaks", "change", "changes", "cost", "costs", "cover", "covers", "drop", "drops",
    "fail", "fails", "hold", "holds", "leak", "leaks", "match", "matches", "need", "needs",
    "override", "overrides", "pass", "passes", "read", "reads", "return", "returns", "run", "runs",
    "show", "shows", "skip", "skips", "stay", "stays", "store", "stores", "support", "supports",
    "want", "wants", "write", "writes",
}
_OBJECT_FOLLOWERS = {
    "all", "every", "each", "any", "no", "the", "a", "an", "both", "most", "many", "some",
    "my", "your", "their", "its", "our", "this", "that", "these", "those",
    "them", "us", "him", "her", "me", "themselves", "itself", "ourselves", "yourselves",
    "myself", "himself", "herself", "everything", "nothing", "something", "anything",
    "everyone", "someone", "anyone", "nobody", "none", "others", "another",
}
_MANNER_ADVERBS = {
    "fast", "cleanly", "well", "automatically", "correctly", "reliably", "safely", "properly",
}
_PREDICATE_FOLLOWERS = _OBJECT_FOLLOWERS | _MANNER_ADVERBS
# Irregular English past forms that are strictly simple past (never passive past participles).
_SIMPLE_PAST_ONLY = {
    "became", "began", "blew", "broke", "came", "chose", "drew", "drove", "fell", "flew",
    "forgot", "froze", "gave", "grew", "hid", "knew", "ran", "rang", "rose", "sang", "sank",
    "saw", "shrank", "spoke", "stole", "swam", "threw", "took", "went", "woke", "wore", "wrote",
}
# Irregular past/participle verb forms beyond regular `-ed`.
_IRREGULAR_PAST = _SIMPLE_PAST_ONLY | {
    "bent", "bound", "bought", "brought", "built", "burnt", "caught", "cost", "cut", "dealt",
    "dug", "fed", "felt", "fought", "found", "heard", "held", "hit", "hung", "hurt", "kept",
    "learnt", "led", "left", "lent", "let", "lost", "made", "meant", "met", "paid", "put",
    "read", "said", "sat", "sent", "set", "shed", "shut", "slept", "slid", "sold", "sought",
    "spent", "split", "spread", "stood", "stuck", "struck", "swept", "taught", "thought", "told",
    "understood", "won", "wound",
}
# Strictly intransitive regular past forms (cannot act as a passive participle after a noun).
_INTRANSITIVE_PAST = {
    "belonged", "crashed", "depended", "differed", "disappeared", "existed", "expired", "failed",
    "happened", "mattered", "occurred", "persisted", "remained", "stayed", "succeeded", "survived",
    "vanished", "worked",
}
# Pronouns and determiners that introduce a contact (zero-)relative clause after an object NP
# (`Keep files you always need.`, `Keep files the reviewer always requests.`,
# `Audit records reviewers always request.`).
_CONTACT_REL_PRONOUNS = {
    "i", "you", "we", "they", "he", "she", "it", "everyone", "someone", "anyone", "nobody",
}
_CONTACT_REL_DETS = {
    "the", "a", "an", "this", "these", "those", "my", "our", "your", "its", "their",
    "every", "each", "all", "some", "most", "many", "both", "any", "no",
}
# Imperative verbs that are not used as noun-phrase modifiers (`Keep files reviewers always request.`,
# `Keep data CI always needs.`).
_STRICT_IMPERATIVE_VERBS = {
    "ask", "avoid", "choose", "cite", "clarify", "describe", "do", "don't", "dont", "enforce",
    "ensure", "explain", "forbid", "forget", "honor", "ignore", "inform", "keep", "leave", "let",
    "let's", "obey", "omit", "prefer", "preserve", "prevent", "prohibit", "protect", "remember",
    "remind", "respect", "retain", "summarize", "tell", "warn",
}
_NP_INTRODUCERS = {
    "the", "a", "an", "all", "every", "each", "any", "no", "this", "that", "these", "those",
    "my", "our", "your", "its", "their", "some", "many", "most", "few", "both", "either", "neither",
    "in", "on", "at", "for", "with", "without", "from", "by", "of", "into", "onto", "over", "under",
    "across", "through", "between", "among", "during", "against", "within", "about", "around",
    "via", "per", "after", "before", "until", "to",
}
_CAUSATIVE_VERBS = {"make", "let", "let's", "have", "help", "watch", "see", "hear"}
# Prepositions, focusing adverbs, and conditional/temporal subordinators that legitimately attach
# a comma modifier to an earlier imperative clause (cannot act as a gerund subject).
# Determiners/quantifiers that start subject NPs ("both", "either", "neither", "only", "even",
# "not", "mostly", "mainly") are intentionally excluded.
_PREP_ADV_MODIFIERS = {
    "for", "with", "without", "in", "on", "at", "to", "from", "by", "of", "into", "onto",
    "over", "under", "through", "across", "between", "among", "during", "against", "within",
    "about", "around", "via", "per", "except", "besides", "plus", "minus", "beyond", "near",
    "toward", "towards", "upon", "unlike", "like",
    "especially", "particularly", "notably", "specifically", "such", "rather", "instead", "regardless",
    "if", "unless", "when", "whenever", "while", "before", "after", "until", "whether",
}
# Non-verbal `-ing` words (pronouns and pure nouns) that cannot start an imperative participial modifier.
_NOT_PARTICIPLE = {
    "everything", "something", "nothing", "anything", "thing", "string", "ring", "king", "wing",
    "spring", "ceiling", "morning", "evening", "meaning", "tooling", "billing", "pricing",
}
_DISCOURSE_FILLERS = {"please", "then", "first", "again", "too", "however", "though", "also", "now"}
_REQUIREMENT = re.compile(r"(?<![A-Za-z])(?:must|should|shall|need(?:s|ed)?\s+to|needs?|wants?|wanted|would\s+like"
                          r"|ha(?:ve|s)\s+to|make\s+sure|required|requires?)(?![A-Za-z])", re.I)


def _is_commit(token: str, root: Optional[Path], cache: Optional[Dict[str, bool]] = None) -> bool:
    """7-40 lowercase hex: mixed digits+letters match statically; pure-digit (e.g. `5924947`) or pure-letter
    tokens count only when they resolve to an actual commit whose SHA starts with `token` in `root`."""
    if _COMMIT.fullmatch(token):
        return True
    if root is None or not _HEX_TOKEN.fullmatch(token):
        return False
    if cache is not None and token in cache:
        return cache[token]
    found = False
    if (root / ".git").exists():
        resolved = gitio.resolve_commit(root, token)
        found = bool(resolved and resolved.startswith(token))
    if cache is not None:
        cache[token] = found
    return found


def _path_like(text: str, root: Optional[Path]) -> bool:
    """A path in backticks (v0.8.6): an extension on the last part, or a directory that exists in the repo."""
    if not text or text.startswith("-") or any(ch.isspace() for ch in text):
        return False
    bare = _LINE_SUFFIX.sub("", text)
    if _EXTENSION.search(bare):
        return True
    if root is None or bare.startswith("/") or ".." in bare.split("/"):
        return False
    folder = _GLOB_SUFFIX.sub("", bare)
    try:
        return bool(folder) and (root / folder).is_dir()
    except OSError:
        return False


def _backtick_source(span: str, root: Optional[Path], commit_cache: Optional[Dict[str, bool]] = None) -> bool:
    text = span.strip()
    if not text or text.startswith("-"):
        return False  # a command-line option such as `--json/--text` is not a source
    if _URL.match(text) or _RECEIPT.fullmatch(text) or _is_commit(text, root, commit_cache):
        return True
    if "#" in text:
        head = text.split("#", 1)[0]
        return bool(head) and not any(ch.isspace() for ch in head) and bool(_EXTENSION.search(head))
    return _path_like(text, root)


def _has_source(sentence: str, root: Optional[Path] = None,
                commit_cache: Optional[Dict[str, bool]] = None) -> bool:
    if any(_backtick_source(span, root, commit_cache) for span in _BACKTICK.findall(sentence)):
        return True
    outside = _BACKTICK.sub(" ", sentence)
    if _LINK.search(outside) or _URL.search(outside) or _COMMIT.search(outside) or _RECEIPT.search(outside):
        return True
    if root is not None:
        return any(_is_commit(token, root, commit_cache) for token in _HEX_TOKEN.findall(outside))
    return False


def _is_imperative_verb(word: str) -> bool:
    if word in _VERBS:
        return True
    if len(word) >= 6 and word.endswith(("ize", "ify")):
        return True
    for prefix in _VERB_PREFIXES:
        if word.startswith(prefix) and word[len(prefix):] in _VERBS:
            return True
    return False


def _clause_tokens(text: str) -> tuple:
    plain = _BACKTICK.sub(" x ", text)
    lead = _LEAD.sub("", plain)
    if not lead[:1].isascii() or not lead[:1].isalpha():
        return [], []
    raw_words = [w.replace("’", "'") for w in re.findall(r"[A-Za-z][A-Za-z'’-]*", lead)]
    return [w.lower() for w in raw_words], raw_words


def _clause_words(text: str) -> List[str]:
    return _clause_tokens(text)[0]


_NON_PLURAL_S = {
    "always", "afterwards", "backwards", "besides", "does", "downwards", "forwards", "has",
    "hers", "his", "its", "minus", "nowadays", "ours", "perhaps", "plus", "regardless",
    "sometimes", "theirs", "this", "thus", "towards", "unless", "upwards", "was", "whereas",
    "yes", "yours",
}
_REL_SKIP_WORDS = (
    _NP_INTRODUCERS | _POST_NOUN_PREPS | _POST_NOUN_ADVERBS | _COORD
    | {"not", "always", "never", "only", "just", "still", "already", "also", "really", "very",
       "too", "almost", "ever", "often", "seldom", "sometimes", "even", "rather", "quite"}
)


def _is_plural_noun(word: str) -> bool:
    return (len(word) >= 4 and word.endswith("s")
            and not word.endswith(("ss", "us", "is"))
            and word not in _NON_PLURAL_S)


def _past_stem_in(word: str, verbs: Set[str]) -> bool:
    if len(word) < 4 or not word.endswith("ed"):
        return False
    if word.endswith("ied") and len(word) >= 5 and (word[:-3] + "y") in verbs:
        return True
    if word[:-2] in verbs or word[:-1] in verbs:
        return True
    if len(word) >= 6 and word[-3] == word[-4] and word[:-3] in verbs:
        return True
    return False


def _is_past_verb(word: str) -> bool:
    if word in _IRREGULAR_PAST:
        return True
    verbs = _VERBS | _REL_VERBS | _PURE_FINITE_VERBS
    if _past_stem_in(word, verbs):
        return True
    for prefix in _VERB_PREFIXES:
        if word.startswith(prefix) and _past_stem_in(word[len(prefix):], verbs):
            return True
    return False


def _is_pure_finite_past(word: str) -> bool:
    return word in _SIMPLE_PAST_ONLY or _past_stem_in(word, _PURE_FINITE_VERBS)


def _is_rel_verb(word: str) -> bool:
    """True for a finite verb that can head a relative clause inside a noun-phrase subject."""
    if word in _FINITE_AUX or word in _DO_AUX or word in _REL_VERBS or _is_imperative_verb(word):
        return True
    if word in _MODIFIER_PREDICATES or _is_past_verb(word):
        return True
    if len(word) >= 5 and word.endswith("ed"):
        return True
    if len(word) >= 5 and word.endswith("s"):
        stem = word[:-2] if word.endswith(("es",)) and word[:-2] in (_REL_VERBS | _VERBS) else word[:-1]
        if stem in _REL_VERBS:
            return True
    return False


def _is_3sg_verb(word: str) -> bool:
    """True when `word` is the 3rd-person singular inflection of a known verb."""
    if word in _MODIFIER_PREDICATES:
        return True
    if len(word) < 4 or not word.endswith("s"):
        return False
    verbs = _VERBS | _REL_VERBS
    if word.endswith("ies") and (word[:-3] + "y") in verbs:
        return True
    if word.endswith("es") and word[:-2] in verbs:
        return True
    return word[:-1] in verbs


def _is_positional_rel_verb(words: List[str], idx: int, raw_words: Optional[List[str]] = None,
                            seg_start: int = 0) -> bool:
    """True when `words[idx]` occupies the finite-verb position of a relative clause even if the
    verb is not in the built-in vocabulary (`supervisors always contact`, `supervisors contact`,
    `Alice contacts`)."""
    if idx <= seg_start:
        return False
    word = words[idx]
    prev = words[idx - 1]
    if word in _REL_SKIP_WORDS or word.endswith("ly"):
        return False
    if prev in ("always", "never"):
        return True
    if (_is_plural_noun(prev) or prev in _CONTACT_REL_PRONOUNS) and not _is_plural_noun(word):
        return True
    if (raw_words is not None and raw_words[idx - 1][:1].isupper() and not raw_words[idx - 1].isupper()
            and ((len(word) >= 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")))
                 or (len(word) >= 5 and word.endswith("ed")))):
        return True
    return False


def _has_object_follower(words: List[str], idx: int) -> bool:
    nxt = words[idx + 1] if idx + 1 < len(words) else ""
    if not nxt:
        return False
    if nxt in _OBJECT_FOLLOWERS:
        return True
    if nxt in ("it", "you"):
        nxt2 = words[idx + 2] if idx + 2 < len(words) else ""
        # Avoid reading a contact-relative subject (`all build files it needs`) as a direct object.
        return not nxt2 or not (_is_rel_verb(nxt2) or _is_3sg_verb(nxt2) or nxt2 in ("always", "never"))
    return False


def _has_predicate_follower(words: List[str], idx: int) -> bool:
    nxt = words[idx + 1] if idx + 1 < len(words) else ""
    return _has_object_follower(words, idx) or nxt in _MANNER_ADVERBS


def _is_finite_past_predicate(words: List[str], idx: int) -> bool:
    """True when `words[idx]` is an active or intransitive finite past-tense verb rather than a
    prenominal or reduced-passive past participle (`archived entries`, `entries retained for review`)."""
    word = words[idx]
    prev = words[idx - 1] if idx > 0 else ""
    nxt = words[idx + 1] if idx + 1 < len(words) else ""
    if prev in _NP_INTRODUCERS:
        return False
    if word in _SIMPLE_PAST_ONLY:
        return True
    if word in _INTRANSITIVE_PAST:
        return (not nxt or nxt in _MANNER_ADVERBS or nxt in _POST_NOUN_PREPS
                or nxt in _POST_NOUN_ADVERBS or nxt.endswith("ly")
                or _has_object_follower(words, idx) or _is_participle_starter(nxt))
    if word in _CATENATIVE_PAST and (_is_participle_starter(nxt) or nxt == "to"):
        return True
    if not _is_past_verb(word):
        return False
    if _has_object_follower(words, idx):
        return True
    subj_prev = words[idx - 2] if prev in ("always", "never") and idx >= 2 else prev
    if _is_pure_finite_past(word) and _is_plural_noun(subj_prev) and nxt:
        if nxt not in _POST_NOUN_PREPS and nxt not in _POST_NOUN_ADVERBS and not nxt.endswith("ly"):
            return True
    return False


def _is_postnominal_adverb_modifier(words: List[str], idx: int) -> bool:
    """True when `always`/`never` at `idx` modifies a postnominal passive participle, present
    participle, or pure adjective (`entries always needed for triage`, `entries always archived
    in S3`, `entries always matching legacy formats`, `entries always available for triage`)
    rather than introducing a finite main-clause verb."""
    target_idx = idx + 1
    if target_idx < len(words) and words[target_idx].endswith("ly") and target_idx + 1 < len(words):
        target_idx += 1
    nxt = words[target_idx] if target_idx < len(words) else ""
    if not nxt:
        return True
    if nxt in _POSTNOMINAL_ADJS or _is_participle_starter(nxt):
        return True
    if _is_past_verb(nxt) and not _is_finite_past_predicate(words, target_idx):
        return True
    if len(nxt) >= 5 and nxt.endswith("ed") and nxt not in _INTRANSITIVE_PAST:
        nxt2 = words[target_idx + 1] if target_idx + 1 < len(words) else ""
        if not nxt2 or nxt2 in _POST_NOUN_PREPS or nxt2 in _POST_NOUN_ADVERBS or nxt2.endswith("ly"):
            return True
    return False


def _has_rel_verb_later(words: List[str], start: int = 0, min_offset: int = 1,
                        raw_words: Optional[List[str]] = None) -> bool:
    for j in range(start + min_offset, len(words)):
        w = words[j]
        if w in _CLAUSE_SUBORDINATORS:
            break
        if words[j - 1] in _NP_INTRODUCERS:
            continue
        if _is_rel_verb(w) or _is_3sg_verb(w) or _is_positional_rel_verb(words, j, raw_words, seg_start=start):
            return True
    return False


def _starts_contact_relative(words: List[str], idx: int, raw_words: Optional[List[str]] = None,
                             allow_strict_starter: bool = True, allow_dets: bool = True) -> bool:
    """True when `words[idx:]` starts a zero-relative clause (`Keep files reviewers always request.`,
    `Keep files you always need.`, `Keep files the reviewer always requests.`,
    `Audit records CI always checks.`, `Audit records reviewers always request never expire.`)."""
    word = words[idx]
    prev = words[idx - 1]
    nxt = words[idx + 1] if idx + 1 < len(words) else ""
    if word in _FINITE_AUX or word in _DO_AUX or word in ("always", "never", "not"):
        return False
    if word in _CONTACT_REL_PRONOUNS:
        return _has_rel_verb_later(words, start=idx, min_offset=1, raw_words=raw_words)
    if allow_dets and word in _CONTACT_REL_DETS:
        if nxt in (_FINITE_AUX | _DO_AUX | {"always", "never", "not"}):
            return False
        return _has_rel_verb_later(words, start=idx, min_offset=2, raw_words=raw_words)
    if (_is_plural_noun(prev) and _is_plural_noun(word)
            and word not in _PURE_VERBAL_PREDICATES
            and not (_is_3sg_verb(word) and _has_object_follower(words, idx))):
        return _has_rel_verb_later(words, start=idx, min_offset=1, raw_words=raw_words)
    if (_is_plural_noun(prev) and raw_words is not None and raw_words[idx][:1].isupper()
            and word not in _PURE_VERBAL_PREDICATES):
        return _has_rel_verb_later(words, start=idx, min_offset=1, raw_words=raw_words)
    if (allow_strict_starter and words[0] in _STRICT_IMPERATIVE_VERBS
            and word not in (_PURE_FINITE_VERBS | _POST_NOUN_PREPS | _POST_NOUN_ADVERBS)
            and not _is_past_verb(word)):
        return _has_rel_verb_later(words, start=idx, min_offset=1, raw_words=raw_words)
    return False


def _has_post_relative_predicate(rel_words: List[str], has_subject: bool = False,
                                 raw_words: Optional[List[str]] = None) -> bool:
    """True when a subject-modifying relative clause (`that ...` or a zero-relative clause when
    `has_subject=True`) has already completed its own verb and is followed by a main-clause finite
    predicate (`Audit logs that contain tokens never expire.`, `Audit logs that contain tokens
    retained all events.`, `Audit logs that contain all entries summarize them.`, `Audit records
    reviewers always request never expire.`). Iterative so arbitrarily deep nested relative clauses
    run in O(n) time and O(1) stack depth."""
    seg_start = 0
    seen_rel_verb = False
    in_rel_aux = False
    after_coord = False
    in_infinitive = False
    idx = 0
    n = len(rel_words)
    while idx < n:
        word = rel_words[idx]
        prev = rel_words[idx - 1] if idx > seg_start else ""
        nxt = rel_words[idx + 1] if idx + 1 < n else ""
        if word in _RELATIVE_PRONOUNS and seen_rel_verb and not in_rel_aux:
            seg_start = idx + 1
            has_subject = False
            seen_rel_verb = False
            in_rel_aux = False
            after_coord = False
            in_infinitive = False
            idx += 1
            continue
        if word in _CLAUSE_SUBORDINATORS:
            break
        if word == "to":
            in_infinitive = True
            after_coord = False
            in_rel_aux = False
            idx += 1
            continue
        if in_infinitive:
            if word in ("not", "always", "never", "only", "just"):
                idx += 1
                continue
            in_infinitive = False
            if word not in _NP_INTRODUCERS:
                idx += 1
                continue  # infinitive verb (`to retain`, `to never expire`) is not a finite main verb
        if word in _COORD:
            after_coord = True
            in_rel_aux = False
            idx += 1
            continue
        if after_coord:
            if word in _LEAD_ADVERBS:
                idx += 1
                continue  # e.g. `and never expire`, `and then drop`
            if word in _CLAUSE_TAKING_VERBS:
                break
            if word in _FINITE_AUX or word in _DO_AUX:
                # Coordinated auxiliary inside the relative clause (`that are archived and have never expired`).
                seen_rel_verb = True
                in_rel_aux = True
                after_coord = False
                idx += 1
                continue
            if _is_rel_verb(word) or word in _PURE_FINITE_VERBS or _is_3sg_verb(word):
                # Coordinated verb inside the relative clause (`that are archived and retain all tags`).
                seen_rel_verb = True
                in_rel_aux = False
                after_coord = False
                idx += 1
                continue
            after_coord = False
        if not seen_rel_verb:
            if (not has_subject or idx > seg_start) and prev not in _NP_INTRODUCERS:
                if (_is_rel_verb(word) or _is_3sg_verb(word)
                        or _is_positional_rel_verb(rel_words, idx, raw_words, seg_start=seg_start)):
                    seen_rel_verb = True
                    in_rel_aux = word in _FINITE_AUX or word in _DO_AUX
            idx += 1
            continue
        # Still inside the relative clause's own auxiliary phrase (`are always old`, `are not always clean`,
        # `do not always match`, `have never expired`, `have been archived`).
        if in_rel_aux:
            if word in ("not", "been", "being", "always", "never", "only", "just", "still", "already", "also"):
                idx += 1
                continue
            in_rel_aux = False
            idx += 1
            continue  # participle / complement completing the relative clause's auxiliary
        if (idx > seg_start and prev not in _NP_INTRODUCERS
                and _starts_contact_relative(rel_words, idx, raw_words,
                                             allow_strict_starter=False, allow_dets=False)):
            seg_start = idx
            has_subject = True
            seen_rel_verb = False
            in_rel_aux = False
            after_coord = False
            in_infinitive = False
            idx += 1
            continue
        if word in _FINITE_AUX or word in _DO_AUX:
            return True
        if word in ("always", "never"):
            if _is_postnominal_adverb_modifier(rel_words, idx):
                idx += 1
                continue
            return True
        if prev not in _NP_INTRODUCERS:
            if word in _PURE_FINITE_VERBS:
                return True
            if _is_finite_past_predicate(rel_words, idx):
                return True
            if word in _CATENATIVE_PRESENT and (_is_participle_starter(nxt) or nxt == "to"):
                return True
            if (word in _OBJECT_TAKING_PREDICATES or _is_imperative_verb(word) or word in _REL_VERBS
                    or _is_3sg_verb(word)) and _has_predicate_follower(rel_words, idx):
                return True
        idx += 1
    return False


def _is_imperative_clause(text: str) -> bool:
    """True when `text` itself begins with an English imperative verb rather than a noun-phrase subject."""
    words, raw_words = _clause_tokens(text)
    while words and words[0] in _LEAD_ADVERBS:
        words = words[1:]
        raw_words = raw_words[1:]
    if not words or not _is_imperative_verb(words[0]):
        return False
    if len(words) >= 2 and words[1] in _IMPERATIVE_OBJECTS:
        return True
    if words[0] in _CLAUSE_TAKING_VERBS:
        return True
    causative = words[0] in _CAUSATIVE_VERBS
    # Multi-word noun subjects ("Audit logs from failed runs are always retained.", "Audit logs and metrics
    # never expire.", "Audit logs that contain tokens retain all events.") carry a finite predicate in the
    # main clause.
    after_coord = False
    in_infinitive = False
    for idx in range(1, len(words)):
        word = words[idx]
        prev = words[idx - 1]
        nxt = words[idx + 1] if idx + 1 < len(words) else ""
        if word in _CLAUSE_SUBORDINATORS:
            # A relative clause after a multi-word noun phrase (`Audit logs that ...`) may still be
            # followed by the main-clause predicate; a complement clause right after the verb
            # (`Check that ...`) is part of the imperative.
            if (idx >= 2 and word in _RELATIVE_PRONOUNS
                    and _has_post_relative_predicate(words[idx + 1:], raw_words=raw_words[idx + 1:])):
                return False
            break
        if word == "to":
            in_infinitive = True
            after_coord = False
            continue
        if in_infinitive:
            if word in ("not", "always", "never", "only", "just"):
                continue
            in_infinitive = False
            if word not in _NP_INTRODUCERS:
                continue
        if word in _COORD:
            after_coord = True
            continue
        if after_coord and word in _LEAD_ADVERBS:
            continue
        if after_coord and word in _CLAUSE_TAKING_VERBS:
            break
        if after_coord and (word in _DO_AUX or _is_imperative_verb(word) or word in _PURE_FINITE_VERBS
                            or _is_past_verb(word)):
            after_coord = False
            continue
        after_coord = False
        if (not causative and idx >= 2 and prev not in _NP_INTRODUCERS
                and _starts_contact_relative(words, idx, raw_words)):
            if _has_post_relative_predicate(words[idx:], has_subject=True, raw_words=raw_words[idx:]):
                return False
            break
        if word in _FINITE_AUX or word in _DO_AUX:
            return False
        if word in ("always", "never"):
            if _is_postnominal_adverb_modifier(words, idx):
                continue
            return False
        if not causative and idx >= 2 and prev not in _NP_INTRODUCERS:
            if word in _PURE_FINITE_VERBS:
                return False
            if _is_finite_past_predicate(words, idx):
                return False
            if word in _CATENATIVE_PRESENT and (_is_participle_starter(nxt) or nxt == "to"):
                return False
            if word in _OBJECT_TAKING_PREDICATES and _has_predicate_follower(words, idx):
                return False
        if (not causative and idx >= 3 and prev in ("all", "both")
                and _is_plural_noun(words[idx - 2]) and words[idx - 2] not in _NP_INTRODUCERS):
            # Floating quantifier after a plural subject (`Build files all pass validation.`, `Audit logs all expire.`).
            if (word in _PURE_FINITE_VERBS or word in _OBJECT_TAKING_PREDICATES
                    or word in _CATENATIVE_PRESENT or _is_past_verb(word)):
                return False
    return True


def _is_discourse_filler(text: str) -> bool:
    """True for a bare parenthetical politeness/discourse clause such as `, please,` that preserves
    an active imperative chain without starting or ending a clause of its own."""
    words = _clause_words(text)
    return bool(words) and all(w in _DISCOURSE_FILLERS for w in words)


def _is_participle_starter(word: str) -> bool:
    return len(word) >= 5 and word.endswith("ing") and word not in _NOT_PARTICIPLE


def _is_imperative_modifier(text: str) -> bool:
    """True for a comma-attached non-finite, prepositional, adverbial, or conditional modifier phrase
    (e.g. `, including all unit tests.`, `, passing all options explicitly.`) that inherits imperative
    mood from an earlier clause, without introducing its own main-clause finite predicate."""
    words = _clause_words(text)
    if not words:
        return False
    first = words[0]
    is_participle = _is_participle_starter(first)
    if not is_participle and first not in _PREP_ADV_MODIFIERS:
        return False
    if first in _CLAUSE_SUBORDINATORS:
        return True
    for idx in range(1, len(words)):
        word = words[idx]
        prev = words[idx - 1]
        nxt = words[idx + 1] if idx + 1 < len(words) else ""
        if word in _CLAUSE_SUBORDINATORS:
            break
        if word in _FINITE_AUX or (word in _DO_AUX and prev != "to"):
            return False
        if word in ("always", "never") and prev != "to" and not _is_postnominal_adverb_modifier(words, idx):
            return False
        if is_participle and prev != "to":
            if word in _PURE_VERBAL_PREDICATES:
                return False
            if _is_finite_past_predicate(words, idx):
                return False
            if prev not in _NP_INTRODUCERS and _is_3sg_verb(word):
                if _is_plural_noun(prev):
                    return False
                if nxt and nxt not in _POST_NOUN_PREPS and nxt not in _POST_NOUN_ADVERBS and not nxt.endswith("ly"):
                    return False
    return True


def _statement(sentence: str, clause: Optional[str] = None, imperative_chain: bool = False) -> bool:
    """False for an English imperative, its comma-attached modifier, or a requirement, where all / always /
    never are not conclusions."""
    plain_sentence = _BACKTICK.sub(" x ", sentence)
    if _REQUIREMENT.search(plain_sentence):
        return False
    target = clause if clause is not None else sentence
    if _is_imperative_clause(target):
        return False
    if imperative_chain and _is_imperative_modifier(target):
        return False
    return True


def _sentences(line: str) -> List[str]:
    """Split outside backtick spans, so a path like `a.py` or a `|` in code never cuts a sentence."""
    parts, start, depth = [], 0, False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "`":
            depth = not depth
        elif not depth and _SENTENCE.match(line, index):
            parts.append(line[start:index + 1])
            start = index + 1
        index += 1
    parts.append(line[start:])
    return [part for part in parts if part.strip()]


def _clauses(sentence: str) -> List[str]:
    parts, start, depth = [], 0, False
    for index, char in enumerate(sentence):
        if char == "`":
            depth = not depth
        elif not depth and _CLAUSE.match(char):
            parts.append(sentence[start:index + 1])
            start = index + 1
    parts.append(sentence[start:])
    return parts


def _indent(line: str) -> int:
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())


def skipped_lines(lines: List[str]) -> Set[int]:
    """Indexes of the owner's need (owner page item 1) and of the stop conditions (v0.8.6): not the agent's
    judgement, never scanned. Uses the Markdown block recognizer so headings (both ATX and Setext) or labels
    inside code blocks or quotes never start or terminate a skipped region. An item runs to the next list
    item that is not deeper, the next heading, a top-level code block or quote, or a line that is not
    indented after a blank line; a heading with 停手条件 runs to the next real heading of its level or
    higher. A label line that is not a list item (`停手条件：` then a list) runs over the list under it."""
    flags = block_flags(lines)
    headings = heading_blocks(lines)
    heading_by_start = {start: (start, end, level, text) for start, end, level, text in headings}
    heading_lines = {idx for start, end, _, _ in headings for idx in range(start, end + 1)}
    skipped: Set[int] = set()
    index = 0
    while index < len(lines):
        if not flags[index]:
            index += 1
            continue
        if index in heading_by_start:
            start, h_end, level, h_text = heading_by_start[index]
            if "停手条件" in h_text:
                end = h_end + 1
                while end < len(lines):
                    if end in heading_by_start and heading_by_start[end][2] <= level:
                        break
                    end += 1
                skipped.update(range(start, end))
                index = end
                continue
            index = h_end + 1
            continue
        if index in heading_lines:
            index += 1
            continue
        line = lines[index]
        match = _NEED_ITEM.match(line) or _STOP_ITEM.match(line)
        if match is None:
            index += 1
            continue
        base = _indent(line)
        is_item = bool(_LIST_MARK.match(line))
        end = index + 1
        previous_blank = False
        while end < len(lines):
            other = lines[end]
            if not flags[end]:
                if flags[end - 1] and _indent(other) <= base:
                    break  # a top-level code block or quote ends the item
                end += 1
                continue
            if not other.strip():
                previous_blank = True
                end += 1
                continue
            if end in heading_lines:
                break
            deeper = _indent(other) > base
            other_item = bool(_LIST_MARK.match(other))
            if is_item and not deeper and (other_item or previous_blank):
                break  # the next sibling item, or a paragraph after the item
            if not is_item and not deeper and not other_item and previous_blank:
                break  # the label's list has ended
            previous_blank = False
            end += 1
        while end > index + 1 and not lines[end - 1].strip():
            end -= 1
        skipped.update(range(index, end))
        index = end
    return skipped


def unsourced_claims(content: str, root: Optional[Path] = None) -> List[dict]:
    """[{line, text, words}] for the approved body of one alignment record; line numbers are 1-based. `root`
    (the repository) lets a backtick span naming an existing directory, or an all-digit/all-letter commit SHA
    that resolves in the repository, count as a source."""
    lines = approved_part(content).splitlines()
    skipped = skipped_lines(lines)
    heading_lines = {idx for start, end, _, _ in heading_blocks(lines) for idx in range(start, end + 1)}
    commit_cache: Dict[str, bool] = {}
    found: List[dict] = []
    for index, line, plain in plain_lines("\n".join(lines)):
        stripped = line.strip()
        if not plain or not stripped or index in skipped or index in heading_lines or _TABLE_RULE.match(stripped) \
                or stripped.startswith(("主人批准", "补充批准")):
            continue
        text = _COMMENT.sub("", line)
        words: List[str] = []
        sentences: List[str] = []
        for sentence in _sentences(text):
            if _PENDING.search(sentence) or _has_source(sentence, root, commit_cache):
                continue
            hit = []
            cover_next = False
            imperative_chain = False
            for clause in _clauses(sentence):
                ends_colon = clause.rstrip().endswith((":", "："))
                if _HEAD_HEDGE.match(clause):
                    cover_next = True  # `预计：…` covers only the immediately following clause
                    imperative_chain = False
                    continue
                if _is_imperative_clause(clause):
                    next_chain = not ends_colon
                elif imperative_chain and (_is_discourse_filler(clause) or _is_imperative_modifier(clause)):
                    next_chain = not ends_colon
                else:
                    next_chain = False
                if cover_next:
                    cover_next = False
                    imperative_chain = next_chain
                    continue
                if _HEDGE.search(_BACKTICK.sub("", clause)):
                    imperative_chain = next_chain
                    continue
                statement = None
                for match in _CONCLUSION.finditer(_BACKTICK.sub("", clause)):
                    word = match.group(0)
                    if word.lower() in _SOFT_WORDS:
                        if statement is None:
                            statement = _statement(sentence, clause, imperative_chain)
                        if not statement:
                            continue
                    hit.append(word)
                imperative_chain = next_chain
            if hit:
                words.extend(hit)
                sentences.append(sentence.strip(" |\t"))
        if words:
            found.append({"line": index + 1, "text": " … ".join(sentences)[:240],
                          "words": list(dict.fromkeys(words))})
    return found
