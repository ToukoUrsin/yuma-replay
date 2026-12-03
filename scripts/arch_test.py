
import time, bittensor as bt
for ep in ['wss://archive.chain.opentensor.ai:443']:
    t=time.time()
    try:
        st = bt.Subtensor(ep); b = st.block
        m = st.at(b-5000).subnets.metagraph(netuid=19)
        print(ep, 'ok', b, len(m.neurons), round(time.time()-t,1))
    except Exception as e: print(ep, 'ERR', repr(e)[:300])
