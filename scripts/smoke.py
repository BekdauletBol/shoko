import sys, time, json
sys.path.insert(0, '.')
from app.shop_manager import ShopManager
from app.orchestrator import Orchestrator
m = ShopManager('/tmp/shokows'); m.setup(); m.deploy(m.healthy_sha); m.start_traffic()
o = Orchestrator(m)
time.sleep(5)
for sc in sys.argv[1:]:
    m.trigger(sc); time.sleep(15)
    inc = o.start(m.window_start, sc, wait=True)
    print(f"\n===== {sc} -> {inc.result.get('status')} ({inc.result.get('seconds')}s)")
    for e in inc.events:
        print(f"  [{e['agent']:8}] {e['kind']:8} {e['message'][:230]}")
m.stop()
