"""The front door's input, read the way people paste it: a hotkey (or coldkey), or a subnet and UID, maybe a block.

Accepts "SN34 86", "sn 34 uid 86", "SN34/86", "34 86", "subnet 34 uid 86", "netuid=50 125", "Sn63:18", "SN 28 · UID 162",
a sentence that names both ("why did my pay drop on sn28 uid 76?"), our own /why/<netuid>/<uid> links, explorer links
with a hotkey in them, and an SS58 address with spaces around or inside it. An address is checked against its SS58
checksum, so a one-character typo is named as a typo. When nothing can be read, the error says which part is wrong
and shows two examples.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from urllib.parse import unquote

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
B58_RE = "1-9A-HJ-NP-Za-km-z"
EXAMPLES = '"SN34 86" or a hotkey such as 5FvYcv9yqJyFXJwdDdZS9iUMUqzCuM7zMGd77UwcUUkH9T8U'
ROOT_MSG = "SN0 is root: no Yuma epoch; ask about a subnet's UID, e.g. \"SN34 86\"."


class AskError(ValueError):
    """The input could not be read; the message says what is wrong."""


def short(addr: str) -> str:
    return addr[:6] + "…" + addr[-4:] if len(addr) > 12 else addr


def ss58_problem(addr: str) -> str | None:
    """None when `addr` is a valid SS58 address with Bittensor's prefix 42, else what is wrong with it."""
    bad = sorted({c for c in addr if c not in B58})
    if bad:
        return f"has {', '.join(repr(c) for c in bad)}, which no SS58 address contains (no 0, O, I or l)"
    if len(addr) != 48:
        return f"is {len(addr)} characters long; a Bittensor address is 48"
    n = 0
    for c in addr:
        n = n * 58 + B58.index(c)
    try:
        raw = n.to_bytes(35, "big")
    except OverflowError:
        return "is not a valid address (it decodes to more than 35 bytes)"
    if raw[0] != 42:
        return "is not a Bittensor address (SS58 prefix is not 42)"
    if hashlib.blake2b(b"SS58PRE" + raw[:33], digest_size=64).digest()[:2] != raw[33:]:
        return ("is not a valid address (checksum fails): one character is probably mistyped. "
                "Copy it again from your wallet or explorer")
    return None


def _key(addr: str) -> dict:
    p = ss58_problem(addr)
    if p:
        raise AskError(f"{short(addr)} {p}.")
    return {"kind": "key", "address": addr}


def _uid(n: int, u: int, block: int | None = None) -> dict:
    if n == 0:
        raise AskError(ROOT_MSG)
    return {"kind": "uid", "netuid": n, "uid": u, "block": block}


def _from_link(s: str) -> dict:
    u = unquote(s)
    m = re.search(r"/why/(\d{1,5})/(\d{1,5})", u)
    if m:
        e = re.search(r"[?&]e=(\d+)", u)
        return _uid(int(m[1]), int(m[2]), int(e[1]) if e else None)
    ks = re.findall(rf"(?<![{B58_RE}])5[{B58_RE}]{{40,55}}(?![{B58_RE}])", u)
    if ks:
        return _key(ks[0])
    n = re.search(r"(?:subnets?|sn|netuid)[/=](\d{1,5})", u, re.I)
    uid = re.search(r"(?:[?&/]uid[/=]|/neurons?/)(\d{1,5})", u, re.I)
    if n and uid:
        return _uid(int(n[1]), int(uid[1]))
    if n:
        raise AskError(f'That link names SN{n[1]} but no UID: type it as "SN{n[1]} 86" (subnet, then UID).')
    raise AskError("That link has no hotkey and no subnet and UID in it. Paste the hotkey itself (48 characters "
                   f"starting with 5), or type the subnet and UID. Examples: {EXAMPLES}.")


def parse(raw: str) -> dict:
    """{"kind": "key", "address"} or {"kind": "uid", "netuid", "uid", "block"}; raises AskError with what is wrong."""
    s = unicodedata.normalize("NFKC", raw or "")
    s = re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", s).strip().strip("\"'`<>").strip()
    if not s:
        raise AskError('Paste a hotkey, or type a subnet and UID like "SN34 86".')
    if re.search(r"https?://|www\.|\.(?:io|com|ai|dev|app|net|org|xyz)/", s, re.I):
        return _from_link(s)
    # an address, with any spaces around or inside it (a paste that wrapped, or a stray space)
    compact = re.sub(r"\s+", "", s)
    if re.fullmatch(r"5\w{38,57}", compact) and not compact.isdigit():
        return _key(compact)
    ks = re.findall(rf"(?<![{B58_RE}])5[{B58_RE}]{{40,55}}(?![{B58_RE}])", s)
    if ks:
        return _key(ks[0])
    t = s.lower().replace("·", " ").replace("|", " ")
    block = None
    m = re.search(r"\b(?:at\s+|@\s*)?block\s*#?\s*(\d[\d,_]*)", t)
    if m:
        block = int(re.sub(r"\D", "", m[1]))
        t = (t[:m.start()] + " " + t[m.end():]).strip()
    if re.fullmatch(r"\d{1,5}", t):
        raise AskError(f'A UID needs its subnet: type it as "SN34 {t}" (subnet, then UID).')
    sn = re.search(r"\b(?:sn|subnet|netuid|net\s*uid)\s*(?:#|=|:|no\.?)?\s*(\d{1,5})\b", t)
    uid = re.search(r"\buid\s*(?:#|=|:|no\.?)?\s*(\d{1,5})\b", t)
    if sn and uid:
        return _uid(int(sn[1]), int(uid[1]), block)
    if sn:
        nxt = re.match(r"\s*(?:[/:,;.\-]\s*|\s+)(\d{1,5})\b", t[sn.end():])
        if nxt:
            return _uid(int(sn[1]), int(nxt[1]), block)
        if int(sn[1]) == 0:
            raise AskError(ROOT_MSG)
        raise AskError(f'Which UID on SN{sn[1]}? Type the subnet, then the UID: "SN{sn[1]} 86" or "subnet {sn[1]} uid 86". '
                       f"Every recent SN{sn[1]} drop is listed at /drops?netuid={sn[1]}.")
    m = re.fullmatch(r"(\d{1,5})\s*(?:[/:,;.\-]\s*|\s+)(\d{1,5})", t)
    if m:
        return _uid(int(m[1]), int(m[2]), block)
    if uid:
        others = [x for x in re.findall(r"\b\d{1,5}\b", t[:uid.start()] + " " + t[uid.end():])]
        if len(others) == 1:
            return _uid(int(others[0]), int(uid[1]), block)
        raise AskError(f'Found UID {uid[1]} but no subnet: type the subnet first, e.g. "SN34 {uid[1]}" or "subnet 34 uid {uid[1]}".')
    if s[:1] == "5" and len(compact) >= 20:
        raise AskError(f"{short(compact)} is {len(compact)} characters long; a Bittensor address is 48. "
                       "Copy it again from your wallet or explorer.")
    if re.fullmatch(r"5[A-Za-z0-9]{3,}", compact) and re.search(r"[A-Za-z]", compact):
        # one word starting with 5, with letters: an attempt at a hotkey, not a subnet and UID
        raise AskError(f'"{compact}" is not a valid hotkey (bad SS58 address: it {ss58_problem(compact)}). Copy it again from '
                       'your wallet or explorer, or type a subnet and UID like "SN34 86".')
    shown = s if len(s) <= 40 else s[:37] + "…"
    nums = re.findall(r"\d+", t)
    if nums:
        raise AskError(f'Could not read "{shown}": it has the number{"s" if len(nums) > 1 else ""} {", ".join(nums[:3])} '
                       f'but no subnet and UID pair. Type the subnet, then the UID: "SN34 86" or "subnet 34 uid 86".')
    raise AskError(f'Could not read "{shown}": it is not a hotkey (48 characters starting with 5) and has no subnet and '
                   f"UID. Examples: {EXAMPLES}.")
