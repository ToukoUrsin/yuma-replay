"""The front door's input parser (yumareplay.whyask): every spelling of a subnet and UID real users typed, hotkeys with
stray spaces or inside links, SS58 checksum typos, root SN0, and errors that say which part is wrong."""
import pytest

from yumareplay.whyask import AskError, parse, ss58_problem

HK = "5FvYcv9yqJyFXJwdDdZS9iUMUqzCuM7zMGd77UwcUUkH9T8U"      # SN34 UID 86's hotkey
HK63 = "5Fq2wrGHppr81GGtEdSknBQi7uivug54xx2KgReX5aCyRRho"


@pytest.mark.parametrize("s,n,u", [
    ("SN34 UID 86", 34, 86), ("sn 34 uid86", 34, 86), ("sn 34 uid 86", 34, 86), ("SN34/86", 34, 86), ("34 86", 34, 86),
    ("subnet 34 uid 86", 34, 86), ("netuid=50 125", 50, 125), ("50/125", 50, 125), ("SN17 43", 17, 43),
    ("Sn63:18", 63, 18), ("SN 28 · UID 162", 28, 162), ("why did my pay drop on sn28 uid 76?", 28, 76),
    ("uid 86 on 34", 34, 86), ("https://hk-2026-bittensor-global-next.fly.dev/why/34/86", 34, 86),
    ("https://taostats.io/subnets/34/metagraph?uid=86", 34, 86),
])
def test_subnet_and_uid_spellings(s, n, u):
    a = parse(s)
    assert (a["kind"], a["netuid"], a["uid"]) == ("uid", n, u)


def test_block_and_link_epoch():
    assert parse("SN34 86 at block 3000000")["block"] == 3000000
    assert parse("https://x.fly.dev/why/34/86?e=9686953")["block"] == 9686953


@pytest.mark.parametrize("s", [HK, f"   {HK}  ", HK[:20] + " " + HK[20:], HK[:10] + "\n" + HK[10:],
                               f"https://taostats.io/hotkey/{HK}", f"https://x-explorer.io/account/{HK}?tab=stake",
                               f"my hotkey is {HK} please help"])
def test_hotkey_trimmed_and_pulled_out_of_links(s):
    assert parse(s) == {"kind": "key", "address": HK}


def test_checksum_typo_is_named():
    typo = "5FvTdWhAxn5du16LFB7eaEcTkwfYVwVw5AqSLWKibL513LNc"   # one letter of a real hotkey changed case
    assert ss58_problem("5FvTdWhAxn5du16LFB7eAEcTkwfYVwVw5AqSLWKibL513LNc") is None
    with pytest.raises(AskError, match=r"not a valid address \(checksum fails\)"):
        parse(typo)
    with pytest.raises(AskError, match="47 characters long"):
        parse(HK[:-1])
    with pytest.raises(AskError, match="'0'"):
        parse(HK[:5] + "0" + HK[6:])
    assert ss58_problem(HK63) is None


@pytest.mark.parametrize("s,frag", [
    ("SN0 UID 1", "SN0 is root: no Yuma epoch"), ("sn0", "SN0 is root"), ("0/5", "SN0 is root"),
    ("", "Paste a hotkey"), ("86", 'A UID needs its subnet: type it as "SN34 86"'),
    ("my subnet 34, why did miner pay drop", "Which UID on SN34?"), ("SN34 abc", "Which UID on SN34?"),
    ("uid 86", "Found UID 86 but no subnet"), ("🤔💸", 'Examples: "SN34 86" or a hotkey'),
    ("hello 12 13 14", "no subnet and UID pair"), ("https://taostats.io/subnets/34/metagraph", "names SN34 but no UID"),
    ("https://example.com/foo", "That link has no hotkey"),
])
def test_refusals_say_what_is_wrong(s, frag):
    with pytest.raises(AskError, match=None) as e:
        parse(s)
    assert frag in str(e.value)
