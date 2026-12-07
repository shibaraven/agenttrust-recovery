"""Bounded, process-local operational metrics. No request bodies or credentials."""
from collections import Counter, OrderedDict, defaultdict, deque
from threading import Lock


class Metrics:
    def __init__(self, max_tenants=1024):
        self._lock = Lock()
        self._tenants = OrderedDict()
        self.max_tenants = max_tenants

    def observe(self, tenant, name, milliseconds=None):
        with self._lock:
            if tenant not in self._tenants:
                if len(self._tenants) >= self.max_tenants:
                    self._tenants.popitem(last=False)
                self._tenants[tenant] = (Counter(), defaultdict(lambda: deque(maxlen=1000)))
            counts, samples = self._tenants[tenant]
            counts[name] += 1
            if milliseconds is not None:
                samples[name].append(max(0, milliseconds))

    def snapshot(self, tenant):
        with self._lock:
            counts, samples = self._tenants.get(tenant, (Counter(), {}))
            return {
                "scope": "current_tenant", "lifetime": "this API process; bounded to 1024 tenants and 1000 samples per metric",
                "counts": dict(counts),
                "timings_ms": {name: {"samples": len(values), "p95": sorted(values)[max(0, (95 * len(values) + 99) // 100 - 1)]}
                               for name, values in samples.items() if values},
            }
