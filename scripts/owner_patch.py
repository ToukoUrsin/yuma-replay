
import json, sys, glob
sys.path.insert(0,'.')
import bittensor as bt
st = bt.Subtensor('finney')
for f in glob.glob('data/epochs/*.json'):
    d = json.load(open(f)); nu = d['netuid']
    m = st.subnets.metagraph(netuid=nu)
    hk = str(m.owner_hotkey)
    hks = d['meta']['hotkeys']
    d['owner_uid'] = hks.index(hk) if hk in hks else -1
    json.dump(d, open(f,'w'))
    print(nu, d['owner_uid'])
