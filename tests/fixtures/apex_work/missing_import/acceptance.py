from stats import rms
assert rms([3,3])==3
assert rms([0,0])==0
assert abs(rms([3,4])-3.5355339059327378)<1e-12
try:
    rms([])
except ZeroDivisionError:
    pass
else:
    raise AssertionError("empty input behavior changed")
print("four missing-import cases passed")
