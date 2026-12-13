def expires(created_at: int, ttl: int, now: int) -> bool:
    return now > created_at + ttl
