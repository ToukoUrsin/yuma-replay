"""Finney runtime timeline: which spec_version executed which blocks, and the subtensor git tag for each spec.

Reads System.LastRuntimeUpgrade (raw storage, no runtime call) on a block grid and bisects every change. That
item is written by the first block that executes a new runtime, so the value at block B is the spec that
executed B (state_getRuntimeVersion(B) instead gives the runtime of the *next* block).
usage: python spec_timeline.py DAYS [SUBTENSOR_GIT_DIR] > spec_tags.json   (needs: websockets)
       python spec_timeline.py --tags spec_tags.json SUBTENSOR_GIT_DIR      (fill the tag map of an existing file)
"""
import asyncio, json, re, subprocess, sys, time
import websockets

URL = "wss://archive.chain.opentensor.ai:443"
KEY = "0x26aa394eea5630e07c48ae0c9558cef7f9cce9c888469bb1a0dceaa129672ef8"  # System.LastRuntimeUpgrade
BLOCKS_PER_DAY = 7200


class Rpc:
    def __init__(self, ws): self.ws, self.i, self.calls = ws, 0, 0

    async def __call__(self, method, params):
        for attempt in range(8):
            self.i += 1; self.calls += 1
            await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.i, "method": method, "params": params}))
            r = json.loads(await self.ws.recv())
            if "error" not in r: return r["result"]
            wait = min(120, 5 * 2 ** attempt)
            print(f"{method} error {r['error']}, retry in {wait}s", file=sys.stderr, flush=True)
            await asyncio.sleep(wait)
        raise RuntimeError(method)


def decode_upgrade(h):
    b = bytes.fromhex(h[2:]); m = b[0] & 3
    if m == 0: return b[0] >> 2
    if m == 1: return int.from_bytes(b[:2], "little") >> 2
    return int.from_bytes(b[:4], "little") >> 2


async def main():
    days = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    gitdir = sys.argv[2] if len(sys.argv) > 2 else None
    async with websockets.connect(URL, max_size=2 ** 26) as ws:
        rq = Rpc(ws)
        cache = {}

        async def spec(b):
            if b not in cache:
                h = await rq("chain_getBlockHash", [b])
                cache[b] = decode_upgrade(await rq("state_getStorage", [KEY, h]))
                time.sleep(0.05)
            return cache[b]

        head = int((await rq("chain_getHeader", [await rq("chain_getFinalizedHead", [])]))["number"], 16)
        lo = head - int(days * BLOCKS_PER_DAY)
        pts = list(range(lo, head, 10000)) + [head]
        grid = [(b, await spec(b)) for b in pts]
        trans = []
        for (a, sa), (b, sb) in zip(grid, grid[1:]):
            while sa != sb:  # bisect the first block executed by a spec other than sa
                l, r = a, b
                while r - l > 1:
                    m = (l + r) // 2
                    if await spec(m) == sa: l = m
                    else: r = m
                s_new = await spec(r)
                trans.append({"from": sa, "to": s_new, "first_block": r})
                a, sa = r, s_new
    # ranges: [first_block, last_block] executed by each spec
    ranges, cur, start = [], grid[0][1], lo
    for t in trans:
        ranges.append({"spec": cur, "first_block": start, "last_block": t["first_block"] - 1, "starts_before_window": start == lo})
        cur, start = t["to"], t["first_block"]
    ranges.append({"spec": cur, "first_block": start, "last_block": None, "starts_before_window": start == lo})
    out = {"source": URL, "method": "System.LastRuntimeUpgrade at each block = spec that executed it",
           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "head": head, "window_days": days,
           "window_first_block": lo, "rpc_calls": rq.calls, "ranges": ranges, "transitions": trans}
    out["tags"] = tag_map(sorted({r["spec"] for r in ranges}), gitdir)
    print(json.dumps(out, indent=1))


def tag_map(specs, gitdir):
    tags = {}
    for s in specs:
        tag, commit, ok = f"v{s}", None, None
        if gitdir:
            try:
                commit = subprocess.run(["git", "-C", gitdir, "rev-list", "-n1", tag], capture_output=True, text=True, check=True).stdout.strip()
                src = subprocess.run(["git", "-C", gitdir, "show", f"{tag}:runtime/src/lib.rs"], capture_output=True, text=True, check=True).stdout
                m = re.search(r"spec_version:\s*(\d+)", src); ok = bool(m and int(m.group(1)) == s)
            except subprocess.CalledProcessError:
                tag, ok = None, False
        tags[str(s)] = {"tag": tag, "commit": commit, "tag_spec_matches": ok}
    return tags


if __name__ == "__main__":
    if sys.argv[1:2] == ["--tags"]:
        d = json.load(open(sys.argv[2]))
        d["tags"] = tag_map(sorted({r["spec"] for r in d["ranges"]}), sys.argv[3])
        json.dump(d, open(sys.argv[2], "w"), indent=1)
    else:
        asyncio.run(main())
