"""Private incident values. Public copy is built separately from these values."""

import random
from dataclasses import asdict, dataclass
from datetime import datetime

LOCK_APPS = ("reconcile-export", "admin-console", "stock-sync", "inventory-audit", "ops-console")
ABUSIVE_CLIENTS = tuple(f"partner-{n:02d}" for n in range(1, 31))

GUIDE_WAY_IN = ("Triage an alert you don't know", "Drill down from a dashboard spike")
GUIDE_LOCK = ("A rare error in a busy service", "Find the log pattern that matters", "Find the incident window")
GUIDE_CLIENT = ("An increase in rejected sign-ins", "Server errors after a release",
                "Rank failing routes with ES|QL", "Inspect two panels that disagree")
GUIDE_RELEASE = ("Failures after a change", "Server errors after a release",
                 "Rank failing routes with ES|QL", "Compare before and after a release")
GUIDE_DEEP_ERROR = ("Find a slow dependency in a trace", "Correlate a trace with its logs")
GUIDE_SLOW_QUERY = ("Find the log pattern that matters", "Find a slow dependency in a trace")
GUIDE_RETRIES = ("Find a slow dependency in a trace",)
BAD_STOCK_COLUMNS = ("available_stock", "stock_on_hand", "stock_left")
RETRY_REGIONS = ("east", "west")
SLOW_LOOKUPS = (
    ("checkout_shipping_key", "shipping_key"),
    ("checkout_tax_key", "tax_key"),
    ("checkout_risk_key", "risk_key"),
)


@dataclass(frozen=True)
class Incident:
    kind: str
    value: str
    decoy: str
    path: str
    seed: int
    intensity: int = 0
    service: str = ""
    fault: str = ""

    def private(self):
        return asdict(self)

    def page(self, started: datetime, now: datetime):
        ago = max(0, round((now - started).total_seconds() / 60))
        time = started.strftime("%H:%M")
        if self.kind == "lock":
            return f"Placing orders has timed out since {time} ({ago} minutes ago). Browsing still works."
        if self.kind == "client":
            return f"Checkout has been slow and some requests have failed since {time} ({ago} minutes ago)."
        if self.kind == "deep_error":
            return f"Checkout requests have failed since {time} ({ago} minutes ago). Browsing still works."
        if self.kind == "slow_query":
            return f"Checkout has been slow since {time} ({ago} minutes ago). Browsing still works."
        if self.kind == "retries":
            return f"Checkout has been slow since {time} ({ago} minutes ago). Browsing still works."
        return f"Checkout requests have failed more than usual since {time} ({ago} minutes ago)."

    def reveal(self, pid=None):
        if self.kind == "lock":
            return {
                "cause": "A forgotten database session held a lock needed by order writes.",
                "value": str(pid) if pid else self.value,
                "fix": "End the blocking database session, then check that orders work again.",
                "guide": [*GUIDE_WAY_IN, *GUIDE_LOCK],
                "discover": "/app/discover#/?_a=(query:(language:kuery,query:'service.name:postgres'))",
            }
        if self.kind == "client":
            return {
                "cause": "One client sent too many costly requests to orders.",
                "value": self.value,
                "fix": "Block only that client through the platform repo.",
                "guide": [*GUIDE_WAY_IN, *GUIDE_CLIENT],
                "discover": f"/app/discover#/?_a=(query:(language:kuery,query:'service.name:edge and client.application.name:{self.value}'))",
            }
        if self.kind == "deep_error":
            return {
                "cause": "The catalog's checkout setting named a product field that does not exist.",
                "value": f"{self.fault} (commit {self.value})",
                "fix": "Restore the catalog checkout stock column to stock through the platform repo.",
                "guide": [*GUIDE_WAY_IN, *GUIDE_DEEP_ERROR],
                "discover": "/app/discover#/?_a=(query:(language:kuery,query:'service.name:catalog and error.type:UndefinedColumn'))",
            }
        if self.kind == "slow_query":
            return {
                "cause": "An index used by a checkout lookup was removed.",
                "value": self.value,
                "fix": f"Add {self.value} on checkout_lookup (lower({self.fault})), then check checkout speed.",
                "guide": [*GUIDE_WAY_IN, *GUIDE_SLOW_QUERY],
                "discover": "/app/discover#/?_a=(query:(language:kuery,query:'service.name:postgres and message:*checkout_lookup*'))",
            }
        if self.kind == "retries":
            return {
                "cause": "Checkout retried a slow provider region before it succeeded.",
                "value": self.value,
                "fix": f"Set PAYMENT_REGION to {self.decoy} in the storefront deployment through the platform repo.",
                "guide": [*GUIDE_WAY_IN, *GUIDE_RETRIES],
                "discover": f"/app/discover#/?_a=(query:(language:kuery,query:'service.name:storefront and payment.region:{self.value}'))",
            }
        return {
            "cause": f"A new {self.service} version broke {self.path}.",
            "value": self.value,
            "fix": "Revert the commit for that service and keep the healthy release.",
            "guide": [*GUIDE_WAY_IN, *GUIDE_RELEASE],
            "discover": "/app/discover#/?_a=(query:(language:kuery,query:'service.name:platform-reconciler'))",
        }


def choose(seed: int, kind: str | None = None):
    rng = random.Random(seed)
    kind = kind or rng.choice(("release", "client", "lock", "deep_error", "slow_query", "retries"))
    if kind == "lock":
        app, decoy = rng.sample(LOCK_APPS, 2)
        return Incident(kind, app, decoy, rng.choice(("SHARE", "SHARE ROW EXCLUSIVE", "ACCESS EXCLUSIVE")), seed)
    if kind == "client":
        return Incident(kind, rng.choice(ABUSIVE_CLIENTS), "large-partner",
                        rng.choice(("/orders/export", "/orders/report")), seed,
                        rng.choice((16, 20, 24)))
    if kind == "release":
        service = rng.choice(("orders", "storefront"))
        path = "/orders" if service == "orders" else rng.choice(("/checkout", "/cart/checkout"))
        decoy = rng.choice(("catalog", "fulfilment"))
        return Incident(kind, service, decoy, path, seed, rng.choice((1, 2)), service)
    if kind == "deep_error":
        return Incident(kind, "catalog", "", "/checkout", seed, service="catalog",
                        fault=rng.choice(BAD_STOCK_COLUMNS))
    if kind == "slow_query":
        name, column = rng.choice(SLOW_LOOKUPS)
        return Incident(kind, name, "", "/checkout", seed, service="catalog", fault=column)
    if kind == "retries":
        bad = rng.choice(RETRY_REGIONS)
        healthy = next(region for region in RETRY_REGIONS if region != bad)
        return Incident(kind, bad, healthy, "/checkout", seed,
                        intensity=rng.choice((250, 350, 450)), service="storefront")
    raise ValueError(kind)
