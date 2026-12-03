
import bittensor as bt, time, sys
st = bt.Subtensor(sys.argv[1])
b = st.block
try:
    st.at(b-100).subnets.metagraph(netuid=19); print('ok')
except Exception as e:
    print(str(e)[:2000])
