"""Repeat-launch ("farm") names. 16 Dec: 45% of small-dev-buy "runners" were a few names launched again and again
(Anthropic Official Team x38, FOMO Family Official Team x37, CocaCola Offical x23 ...): one operator redeploying a name,
not organic demand. A name launched >= N times inside the data window is treated as a farm and its coins are excluded
from organic back-tests (post_copies.py --exclude-farm N, coin-level studies)."""
import collections


def farm_names(conn, n: int = 3) -> set:
    cnt = collections.Counter(r[0] for r in conn.execute("SELECT name_norm FROM coins") if r[0])
    return {k for k, v in cnt.items() if v >= n}
