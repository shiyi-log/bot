"""监督器、投递进程和运行报告共用的队列条件。"""

LANES = {
    "relay": ("support",), "lookup": ("tron",),
    # 到账通知只对应链上充值，站内充值码不在这个队列里。
    "recharge": ("recharge", "tron"),
    "price_888": ("price_888",), "broadcast": ("broadcasts",),
}


def active_lanes(disabled: frozenset[str]) -> tuple[str, ...]:
    if "telegram" in disabled:
        return ()
    return tuple(lane for lane, required in LANES.items() if disabled.isdisjoint(required))
