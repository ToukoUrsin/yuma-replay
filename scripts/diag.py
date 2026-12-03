
import json, sys, numpy as np
sys.path.insert(0,'.')
from yumareplay import yuma
for nu in sys.argv[1:]:
    x = yuma.EpochInputs.from_dict(json.load(open(f'data/epochs/{nu}.json')))
    r = yuma.run_epoch(x)
    ci = np.array(x.chain_incentive); ci = ci/ci.sum()
    top = lambda a: [(int(i), round(float(a[i]),4)) for i in np.argsort(-a)[:5]]
    vals = [(int(v), round(float(r.stake[v]),3), int(x.block-x.last_update[v])) for v in np.where(np.array(x.validator_permit))[0]]
    print(nu, x.meta['name'], 'chain', top(ci), 'replay', top(r.incentive))
    print('   vals(uid,stake,age)', [v for v in vals if v[1]>0][:12], 'cutoff', x.activity_cutoff)
    for v,row in list(x.weights.items())[:0]: pass
    # who weights chain-top uid
    j = int(np.argmax(ci))
    print('   chain top uid', j, 'reg', x.block_at_registration[j], 'raw weights to it:', {v: round(row.get(j,0),3) for v,row in x.weights.items() if row.get(j)}, 'C', round(float(r.consensus[j]),4))
