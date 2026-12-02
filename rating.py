"""Playing-strength estimates, bot levels, and puzzle rating updates."""
from dataclasses import dataclass
import math

MAIA_RATINGS = (1100, 1200, 1300, 1400, 1500, 1600, 1700, 1800, 1900)
_ESTIMATE_GRID = tuple(range(900, 2125, 25))
_MIN_ESTIMATE_MOVES = 12
_FLOOR = 1e-4
_TEMPER = 0.55
_PRIOR_MEAN = 1500.0
_PRIOR_SD = 380.0
ESTIMATOR_VERSION = 2

_RAPID_MAP = (
    (900, 500), (1100, 700), (1300, 925), (1500, 1150),
    (1700, 1425), (1900, 1725), (2050, 1975), (2200, 2200), (2500, 2550),
)
_BLITZ_MAP = (
    (900, 475), (1100, 675), (1300, 900), (1500, 1125),
    (1700, 1375), (1900, 1675), (2100, 1975), (2300, 2275), (2500, 2525),
)


def nearest_rating(rating, ratings=MAIA_RATINGS):
    return min(ratings, key=lambda r: abs(r - int(rating)))


def is_human_level(rating):
    """Whether a level is within the Maia networks' supported range."""
    return (rating is not None and rating != "max"
            and MAIA_RATINGS[0] - 50 <= int(rating) <= MAIA_RATINGS[-1] + 50)


@dataclass(frozen=True)
class RatingProfile:
    rating: int | None
    temperature: float


def rating_profile(rating):
    if rating == "max" or rating is None:
        return RatingProfile(None, 0.0)
    level = max(400, min(2600, int(rating)))
    # Sampling temperatures for engine-only mode (human=False or fallback).
    temperature = 18.0 * (0.8 / 18.0) ** ((level - 400) / 2200)
    return RatingProfile(level, temperature)


def accuracy_to_rating(accuracy):
    """Rough accuracy → rating reference curve (not blended into Maia estimates)."""
    if accuracy is None:
        return None
    points = ((30, 300), (50, 650), (65, 1000), (75, 1300), (82, 1600), (88, 1900), (93, 2250), (97, 2650), (100, 2900))
    if accuracy <= points[0][0]:
        return points[0][1]
    for (a0, r0), (a1, r1) in zip(points, points[1:]):
        if accuracy <= a1:
            return r0 + (r1 - r0) * (accuracy - a0) / (a1 - a0)
    return points[-1][1]


def _interp_points(value, points):
    if value <= points[0][0]:
        x0, y0 = points[0]
        x1, y1 = points[1]
        return y0 + (value - x0) * (y1 - y0) / (x1 - x0)
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if value <= x1:
            return y0 + (y1 - y0) * (value - x0) / (x1 - x0)
    x0, y0 = points[-2]
    x1, y1 = points[-1]
    return y1 + (value - x1) * (y1 - y0) / (x1 - x0)


def lichess_to_chesscom(rating, time_class="rapid"):
    """Non-linear Lichess → Chess.com conversion across Rapid and Blitz pools."""
    table = _BLITZ_MAP if time_class == "blitz" else _RAPID_MAP
    return max(100, _interp_points(float(rating), table))


def _solve_3x3(matrix, rhs):
    """Solve a 3x3 linear system via Gaussian elimination with partial pivoting."""
    aug = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            return None
        aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        for j in range(col, 4):
            aug[col][j] /= div
        for r in range(3):
            if r != col:
                factor = aug[r][col]
                for j in range(col, 4):
                    aug[r][j] -= factor * aug[col][j]
    return aug[0][3], aug[1][3], aug[2][3]


def _fit_smooth_loglik(tempered_ll):
    """Fit a concave quadratic across the 9 Maia nets, falling back to piecewise-linear."""
    xs = [(r - 1500.0) / 400.0 for r in MAIA_RATINGS]
    ys = [tempered_ll[r] for r in MAIA_RATINGS]
    s0 = float(len(xs))
    s1 = sum(xs)
    s2 = sum(x * x for x in xs)
    s3 = sum(x ** 3 for x in xs)
    s4 = sum(x ** 4 for x in xs)
    b0 = sum(ys)
    b1 = sum(x * y for x, y in zip(xs, ys))
    b2 = sum(x * x * y for x, y in zip(xs, ys))
    coeffs = _solve_3x3([[s0, s1, s2], [s1, s2, s3], [s2, s3, s4]], [b0, b1, b2])

    if coeffs is not None and coeffs[2] < -0.05:
        c0, c1, c2 = coeffs
        x_lo, x_hi = xs[0], xs[-1]
        # Keep extrapolation non-increasing outside [1100, 1900] so tails never blow up.
        slope_lo = max(0.0, c1 + 2.0 * c2 * x_lo)
        slope_hi = min(0.0, c1 + 2.0 * c2 * x_hi)

        def eval_ll(rating):
            x = (rating - 1500.0) / 400.0
            if x < x_lo:
                return (c0 + c1 * x_lo + c2 * x_lo * x_lo) + slope_lo * (x - x_lo)
            if x > x_hi:
                return (c0 + c1 * x_hi + c2 * x_hi * x_hi) + slope_hi * (x - x_hi)
            return c0 + c1 * x + c2 * x * x

        return eval_ll

    points = tuple((float(r), tempered_ll[r]) for r in MAIA_RATINGS)

    def eval_linear(rating):
        if rating <= MAIA_RATINGS[0]:
            return points[0][1]
        if rating >= MAIA_RATINGS[-1]:
            return points[-1][1]
        return _interp_points(float(rating), points)

    return eval_linear


def _estimate_from_loglik(raw_ll, n, *, time_class="rapid"):
    best_ll = max(raw_ll.values())
    rel_ll = {r: raw_ll[r] - best_ll for r in MAIA_RATINGS}
    tempered = {r: _TEMPER * rel_ll[r] for r in MAIA_RATINGS}

    # Discrete 9-net posterior for the bar chart display.
    net_exp = {r: math.exp(tempered[r]) for r in MAIA_RATINGS}
    net_total = sum(net_exp.values())
    curve_weights = {r: w / net_total for r, w in net_exp.items()}

    eval_ll = _fit_smooth_loglik(tempered)
    grid_logp = [
        eval_ll(g) - 0.5 * ((g - _PRIOR_MEAN) / _PRIOR_SD) ** 2
        for g in _ESTIMATE_GRID
    ]
    max_gp = max(grid_logp)
    grid_w = [math.exp(gp - max_gp) for gp in grid_logp]
    gw_total = sum(grid_w)
    grid_probs = [w / gw_total for w in grid_w]

    mean = sum(g * p for g, p in zip(_ESTIMATE_GRID, grid_probs))
    sd = math.sqrt(sum(p * (g - mean) ** 2 for g, p in zip(_ESTIMATE_GRID, grid_probs)))

    # Posterior median
    cum = 0.0
    median = _ESTIMATE_GRID[-1]
    for g, p in zip(_ESTIMATE_GRID, grid_probs):
        cum += p
        if cum >= 0.5:
            median = g
            break

    raw_mode = max(raw_ll, key=raw_ll.get)
    rounded = int(round(median / 25.0) * 25)
    rounded = max(950, min(2050, rounded))
    edge = None
    if raw_mode == MAIA_RATINGS[0] and rounded <= 1125:
        edge = "low"
    elif raw_mode == MAIA_RATINGS[-1] and rounded >= 1875:
        edge = "high"

    spread = max(100.0, sd, 900.0 / math.sqrt(n))
    return {
        "rating": rounded,
        "low": max(600, int(round((rounded - spread) / 25.0) * 25)),
        "high": min(2500, int(round((rounded + spread) / 25.0) * 25)),
        "moves": n,
        "chesscom": int(round(lichess_to_chesscom(rounded, time_class) / 25.0) * 25),
        "method": "maia",
        "edge": edge,
        "version": ESTIMATOR_VERSION,
        "loglik": {str(r): round(rel_ll[r], 6) for r in MAIA_RATINGS},
        "curve": [{"rating": r, "weight": round(curve_weights[r], 4)} for r in MAIA_RATINGS],
    }


def estimate_rating(move_probs, accuracy=None, *, min_moves=_MIN_ESTIMATE_MOVES, time_class="rapid"):
    """Estimate playing strength for one side from Maia policy likelihoods.

    ``move_probs`` is a list of {rating: probability-of-the-played-move} for non-forced,
    non-book moves. Returns None when fewer than ``min_moves`` moves are available.
    """
    n = len(move_probs)
    if n < min_moves:
        return None
    raw_ll = {
        r: sum(math.log(max(_FLOOR, probs.get(r, _FLOOR))) for probs in move_probs)
        for r in MAIA_RATINGS
    }
    return _estimate_from_loglik(raw_ll, n, time_class=time_class)


def pool_estimates(estimates, decay=0.9, *, time_class="rapid"):
    """Combine multiple per-game estimate dicts (newest first) using stored full-precision logliks."""
    pooled_ll = dict.fromkeys(MAIA_RATINGS, 0.0)
    total_moves = 0.0
    used = 0
    for idx, est in enumerate(estimates):
        if not isinstance(est, dict) or not est.get("loglik") or not est.get("moves"):
            continue
        weight = decay ** idx
        ll_map = est["loglik"]
        for r in MAIA_RATINGS:
            pooled_ll[r] += weight * float(ll_map.get(str(r), ll_map.get(r, 0.0)))
        total_moves += weight * float(est["moves"])
        used += 1
    if not used or total_moves < _MIN_ESTIMATE_MOVES:
        return None
    return _estimate_from_loglik(pooled_ll, max(1, int(round(total_moves))), time_class=time_class)


def update_puzzle_rating(rating, rd, inactive_days, opponent, success):
    q = math.log(10) / 400
    rd = min(350, math.sqrt(rd**2 + 34**2 * inactive_days))
    g = 1 / math.sqrt(1 + 3 * (q * 80 / math.pi) ** 2)
    expected = 1 / (1 + 10 ** (g * (opponent - rating) / 400))
    precision = 1 / rd**2 + (q * g) ** 2 * expected * (1 - expected)
    return rating + q * g / precision * (bool(success) - expected), max(60, math.sqrt(1 / precision))
