from window import expires

assert not expires(1_000, 30, 1_029)
assert expires(1_000, 30, 1_030)
assert expires(1_000, 30, 1_031)
assert expires(1_000, 0, 1_000)
assert not expires(1_000, 0, 999)
for ttl in (-1, -100):
    try:
        expires(1_000, ttl, 1_000)
    except ValueError:
        continue
    raise AssertionError("negative TTL must raise ValueError")
