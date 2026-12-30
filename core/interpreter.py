"""Turns a typed sentence into a Request, using fixed word patterns.

The rest of the assistant depends only on `interpret(text, previous) -> Request`, so
another interpreter, such as a local language model, could replace this one. Whatever
it returns can only select one of the read-only answers in core/assistant.py.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, replace

from core import classifier as c

# Intents
YES, NO, HELP, MORE = "yes", "no", "help", "more"
STATUS, WHY_FULL, CHANGES, SCAN = "status", "why_full", "changes", "scan"
FILES, FOLDERS, FOLDER, CATEGORY = "files", "folders", "folder", "category"
DUPLICATES, MOVABLE, MOVE, COPY = "duplicates", "movable", "move", "copy"
ORGANISE, RENAME, NEW_FOLDER = "organise", "rename", "new_folder"
UNKNOWN = "unknown"

GB = 1024 ** 3
_UNITS = {"k": 1024, "m": 1024 ** 2, "g": GB, "t": 1024 * GB}
_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
_NUMBERS = {word: n for n, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_NUMBERS |= {"a": 1, "an": 1, "half a": 0.5}

FILE_TYPES = {
    "videos": "mp4 mkv mov avi wmv webm m4v flv",
    "photos": "jpg jpeg png gif bmp heic webp raw cr2 nef tif tiff psd",
    "music": "mp3 wav flac m4a aac ogg wma",
    "documents": "pdf doc docx xls xlsx ppt pptx txt csv",
    "archives": "zip rar 7z tar gz",
}
_TYPE_WORDS = {
    "videos": r"videos?|movies?|films?", "photos": r"photos?|pictures?|images?",
    "music": r"music|songs?|audio", "documents": r"documents?|pdfs?",
    "archives": r"archives?|zips?|zip files?",
}
_CATEGORY_WORDS = [
    (r"browser caches?", (c.BROWSER_CACHE,)),
    (r"caches?", (c.APP_CACHE, c.BROWSER_CACHE)),
    (r"temp|tmp|temporary", (c.TEMP,)),
    (r"logs?|crash reports?", (c.LOGS,)),
    (r"installers?|setup files?|disk images?|isos?", (c.INSTALLERS,)),
    (r"back ?ups?", (c.BACKUPS,)),
    (r"recycle bin|trash", (c.RECYCLE_BIN,)),
    (r"windows updates?|update files?", (c.UPDATES,)),
    (r"development|developer|npm|node modules", (c.DEVELOPMENT,)),
    (r"virtual machines?|vms?|wsl|docker", (c.VIRTUAL,)),
]
REVIEWABLE = tuple(rule.category for rule in (
    c.TEMP, c.BROWSER_CACHE, c.APP_CACHE, c.LOGS, c.RECYCLE_BIN, c.DOWNLOADS, c.INSTALLERS,
    c.DEVELOPMENT, c.UPDATES, c.OLD_WINDOWS, c.BACKUPS, c.VIRTUAL))

_KNOWN_FOLDERS = "downloads desktop documents pictures videos music appdata onedrive"
# Words before "folder" that describe it rather than name it.
_NOT_NAMES = set(
    "a an the my this that which what each every any some large largest big biggest bigger "
    "huge heavy whole entire same new old temp temporary cache system one main folder is "
    "in on of".split())


@dataclass(frozen=True)
class Request:
    intent: str
    text: str = ""
    drive: str | None = None            # "C:"
    target: str | None = None           # destination drive of a move
    min_size: int | None = None
    max_size: int | None = None
    days: int | None = None
    recent: bool = False                # files created within `days`
    unused: bool = False                # files not changed for `days`
    file_type: str | None = None
    categories: tuple[str, ...] = ()
    folder: str | None = None           # name or full path
    wants_delete: bool = False


def _has(pattern: str, text: str) -> bool:
    return re.search(rf"\b(?:{pattern})\b", text) is not None


# Includes singular and related forms, so that correct words are left as they are.
_VOCABULARY = (
    "folder older large change changes video photo download installers backups caches cached "
    "deleted deletes cleaner create created drives scans scanned organise unused "
    "largest biggest larger bigger folders files temporary duplicate duplicates unnecessary "
    "changed previous storage space cache installer backup downloads videos photos delete "
    "clean organize scan drive").split()


def _fix_typos(text: str) -> str:
    def fix(match: re.Match) -> str:
        word = match.group()
        close = difflib.get_close_matches(word, _VOCABULARY, 1, 0.85)
        return close[0] if close else word
    return re.sub(r"[a-z]{5,}", fix, text)


def _drives(text: str) -> tuple[str | None, str | None]:
    """(drive asked about, destination drive)."""
    # Single letters only count next to a word or sign that marks them as a drive.
    letter = r"([a-z])(?=:)|([b-z])\s+(?:drive|disk)\b|(?:drive|disk)\s+([b-z])\b"
    target = re.search(rf"\b(?:to|into|onto)\s+(?:the\s+|my\s+)?(?:{letter}|([b-z])\b)", text)
    destination = None
    if target:
        destination = next(g for g in target.groups() if g).upper() + ":"
        text = text[:target.start()] + text[target.end():]
    source = re.search(
        rf"\b(?:{letter}|(?:on|in|from|of|scan|rescan|about|and|check)\s+([b-z])\b(?!['’]))",
        text)
    drive = next(g for g in source.groups() if g).upper() + ":" if source else None
    return drive, destination


def _folder(original: str) -> str | None:
    path = re.search(r"[A-Za-z]:\\[^\"“”<>|?*\n]+", original)
    if path:
        found = re.split(r"\s+(?:to|into|onto|on)\s+(?:the\s+|my\s+)?(?:drive\s+)?[A-Za-z]\b",
                         path.group())[0]
        return found.rstrip(" .\\") if len(found.rstrip(" .\\")) > 2 else None
    quoted = re.search(r"[\"“]([^\"”]+)[\"”]", original)
    if quoted:
        return quoted.group(1).strip()
    text = original.lower()
    named = re.search(r"((?:[\w.\-()&+]+\s+){1,4})(?:folder|directory)\b", text)
    if named:
        words = named.group(1).split()
        name = []
        for word in reversed(words):
            if word in _NOT_NAMES or word in _VERBS:
                break
            name.insert(0, word)
        if name:
            return " ".join(name)
    known = re.search(rf"\b(?:my|the|in)\s+({'|'.join(_KNOWN_FOLDERS.split())})\b", text)
    return known.group(1) if known else None


_VERBS = set("move copy transfer check show find open delete remove clean is are does how "
             "big whether if me please transfer relocate shift scan rename from organize organise sort create make".split())


def _sizes(text: str) -> tuple[int | None, int | None]:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*(k|m|g|t)(?:b|igs?|egs?|igabytes?|egabytes?|"
                      r"erabytes?|ilobytes?)?\b", text)
    if not match:
        return None, None
    size = int(float(match.group(1).replace(",", ".")) * _UNITS[match.group(2)])
    if _has("smaller|less than|under|below|up to", text[:match.start()]):
        return None, size
    return size, None


def _days(text: str) -> int | None:
    match = re.search(r"\b(\d+|half a|" + "|".join(sorted(_NUMBERS, key=len, reverse=True))
                      + r")\s+(day|week|month|year)s?\b", text)
    if match:
        number = match.group(1)
        amount = int(number) if number.isdigit() else _NUMBERS[number]
        return max(1, min(round(amount * _DAYS[match.group(2)]), 36500))
    if _has("today|yesterday", text):
        return 1 if "today" in text else 2
    match = re.search(r"\b(?:this|last|past)\s+(day|week|month|year)\b", text)
    return _DAYS[match.group(1)] if match else None


def _intent(text: str, r: Request) -> str:
    if re.fullmatch(r"(yes|yes please|yeah|yep|ok|okay|sure|do it|go ahead|start)", text):
        return YES
    if re.fullmatch(r"(no|no thanks|nope|cancel|stop|not now)", text):
        return NO
    if re.fullmatch(r"(show |show me |see |list )?(more|next)( results| files| items)?", text):
        return MORE
    if re.fullmatch(r"(hi|hello|hey|help|help me|thanks|thank you|commands)", text) or _has(
            "what can you do|how do you work|what can i ask|who are you", text):
        return HELP
    if _has(r"(what|which)\b.*\b(can|could|should)\b.*\bmoved?|movable", text):
        return MOVABLE
    if _has("move|transfer|relocate|shift", text):
        return MOVE
    if _has("copy", text):
        return COPY
    if _has("organi[sz]e|sort", text):
        return ORGANISE
    if _has("rename", text):
        return RENAME
    if _has("(create|make) (a |an )?(new |empty )*(folder|directory)", text):
        return NEW_FOLDER
    if _has("duplicates?|duplicated|same files?|identical", text):
        return DUPLICATES
    if r.wants_delete:
        return FOLDER if r.folder else CATEGORY
    if not r.unused and _has(r"changed|changes|difference|grown?|grew|growing|increased?|suddenly|compare|"
            r"since (the |my )?(last|previous|earlier)( scan)?", text):
        return CHANGES
    if _has("scan|rescan|analy[sz]e", text):
        return SCAN
    if r.folder:
        return FOLDER
    if r.days or r.unused or r.recent:
        return FILES
    if r.categories:
        return CATEGORY
    if _has("why", text):
        return WHY_FULL
    if _has(r"folders|directories|(largest|biggest|large|big|which|what) (folder|directory)", text):
        return FOLDERS
    if r.min_size or r.max_size or r.file_type or _has(
            "large|larger|largest|big|bigger|biggest|huge|heavy|files", text):
        return FILES
    if _has("free space|how much|left|available|status|health|healthy|drives|disks", text):
        return STATUS
    if _has("full|using|uses?|used|taking|takes?|eating|filling|consum(es|ing)|occupying|"
            "space|storage", text):
        return WHY_FULL
    return UNKNOWN


def interpret(original: str, previous: Request | None = None) -> Request:
    """`previous` lets short follow-ups such as "and on D?" build on the last question."""
    original = original.strip()[:500]
    text = re.sub(r"[?!,;]+|\.(?=\s|$)", " ", original.lower())
    text = re.sub(r"\s+", " ", text).strip()
    fixed = _fix_typos(text)

    drive, target = _drives(text)
    minimum, maximum = _sizes(text)
    categories: tuple[str, ...] = ()
    for words, rules in _CATEGORY_WORDS:
        if _has(words, fixed):
            categories = tuple(rule.category for rule in rules)
            break
    wants_delete = _has("delete|remove|clean|clear|erase|wipe|empty|free up|make space|"
                        "cleanup|clean up", fixed)
    if not categories and (wants_delete or _has(
            "unnecessary|junk|useless|unneeded|disposable|garbage|waste|not needed", fixed)):
        categories = REVIEWABLE
    unused = _has("unused|not (been )?(used|opened|modified|touched|changed)|older than|"
                  "(haven'?t|hasn'?t|never) (been )?(used|opened|touched)|old files", fixed)
    recent = not unused and _has(r"recent|recently|new|newest|latest|created|in the (last|past)|"
                  r"(this|last|past) (day|week|month|year)|today|yesterday", fixed)
    request = Request(
        "", original, drive, target, minimum, maximum, _days(text), recent, unused,
        next((name for name, words in _TYPE_WORDS.items() if _has(words, fixed)), None),
        categories, _folder(original), wants_delete)
    if request.folder and request.folder[1:2] == ":":
        request = replace(request, drive=request.folder[:2].upper())
    intent = _intent(fixed, request)

    details = {name: value for name in (
        "drive", "min_size", "max_size", "days", "file_type", "categories", "folder")
        if (value := getattr(request, name))}
    # A few words that only add a detail continue the previous question.
    follow_up = re.match(r"(and|what about|how about|only|just)\b", text) or intent == UNKNOWN
    if previous and details and follow_up:
        merged = replace(previous, text=original, **details)
        if request.days:
            merged = replace(merged, recent=recent, unused=not recent)
        if merged.intent in (FILES, FOLDERS, CATEGORY, FOLDER, WHY_FULL, CHANGES, STATUS,
                             MOVABLE, DUPLICATES):
            if merged.intent == FOLDERS and (request.file_type or request.min_size):
                merged = replace(merged, intent=FILES if request.file_type else FOLDERS)
            if merged.intent in (WHY_FULL, STATUS) and set(details) - {"drive"}:
                return replace(request, intent=intent)
            return merged
    if intent == UNKNOWN and drive:
        intent = STATUS
    return replace(request, intent=intent)
