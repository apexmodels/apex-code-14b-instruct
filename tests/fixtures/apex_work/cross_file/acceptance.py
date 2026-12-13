from consumer import report
from api import compute_total
for values in ([],[1,2,3],[-2,5,-1]):
    assert report(values)==compute_total(values)
print("three cross-file cases passed")
