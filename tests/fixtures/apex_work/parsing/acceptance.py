from parser import parse_count
for text, expected in [("",0),("  ",0),("17",17),(" -9 ",-9),("1_000",1000)]:
    assert parse_count(text)==expected
for text in ("invalid","1.2"):
    try:
        parse_count(text)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")
print("seven parsing cases passed")
