"""Playing-strength estimates, bot levels, and puzzle rating updates."""
from dataclasses import dataclass
import math

MAIA_RATINGS = (1100, 1200, 1300, 1400, 1500, 1600, 1700, 1800, 1900)
_FLOOR = 1e-4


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
    # Sampling temperatures are relative difficulty controls, pending match calibration.
    temperature = 18.0 * (0.8 / 18.0) ** ((level - 400) / 2200)
    return RatingProfile(level, temperature)


def accuracy_to_rating(accuracy):
    """Rough accuracy → rating curve used outside Maia's 1100–1900 window."""
    if accuracy is None:
        return None
    points = ((30, 300), (50, 650), (65, 1000), (75, 1300), (82, 1600), (88, 1900), (93, 2250), (97, 2650), (100, 2900))
    if accuracy <= points[0][0]:
        return points[0][1]
    for (a0, r0), (a1, r1) in zip(points, points[1:]):
        if accuracy <= a1:
            return r0 + (r1 - r0) * (accuracy - a0) / (a1 - a0)
    return points[-1][1]


def lichess_to_chesscom(rating):
    """Approximate conversion: Maia ratings are Lichess-scale, which runs higher than Chess.com below ~2300."""
    offset = 350 if rating <= 1500 else max(100, 350 - (rating - 1500) * 0.2)
    return max(100, rating - offset)


def estimate_rating(move_probs, accuracy):
    """Estimate playing strength for one side.

    ``move_probs`` is a list of {rating: probability-of-the-played-move} for the moves that
    count (not forced, not book). Each Maia net acts as a hypothesis; the log-likelihood of
    the moves under each net gives a posterior over 1100..1900. Accuracy extends the scale
    beyond the window Maia was trained on.
    """
    acc_rating = accuracy_to_rating(accuracy)
    n = len(move_probs)
    if n < 4:
        return None  # too few judged (non-book, non-forced) moves to say anything honest

    loglik = {r: sum(math.log(max(_FLOOR, probs.get(r, _FLOOR))) for probs in move_probs) for r in MAIA_RATINGS}
    best_ll = max(loglik.values())
    # Temper the likelihood: moves within a game are correlated, so don't treat them as independent.
    tempered = {r: math.exp(0.6 * (ll - best_ll)) for r, ll in loglik.items()}
    total = sum(tempered.values())
    weights = {r: w / total for r, w in tempered.items()}
    maia_mean = sum(r * w for r, w in weights.items())
    maia_sd = math.sqrt(sum(w * (r - maia_mean) ** 2 for r, w in weights.items()))

    mode = max(weights, key=weights.get)
    estimate = maia_mean
    # Maia cannot see below 1100 or above 1900. A peak on an edge net means "this rating or
    # beyond", so let accuracy carry the estimate past the edge instead of averaging inward.
    if acc_rating is not None:
        if mode == MAIA_RATINGS[0]:
            estimate = min(maia_mean, 0.35 * MAIA_RATINGS[0] + 0.65 * min(acc_rating, MAIA_RATINGS[0] + 100))
        elif mode == MAIA_RATINGS[-1]:
            estimate = max(maia_mean, 0.35 * MAIA_RATINGS[-1] + 0.65 * max(acc_rating, MAIA_RATINGS[-1] - 100))
        else:
            estimate = 0.8 * maia_mean + 0.2 * acc_rating
    spread = max(75.0, maia_sd, 450.0 / math.sqrt(n))
    estimate = max(200.0, min(2900.0, estimate))
    return {
        "rating": int(round(estimate / 25) * 25),
        "low": int(round((estimate - spread) / 25) * 25),
        "high": int(round((estimate + spread) / 25) * 25),
        "moves": n,
        "chesscom": int(round(lichess_to_chesscom(estimate) / 25) * 25),
        "method": "maia",
        "curve": [{"rating": r, "weight": round(weights[r], 4)} for r in MAIA_RATINGS],
    }


def update_puzzle_rating(rating, rd, inactive_days, opponent, success):
    q = math.log(10) / 400
    rd = min(350, math.sqrt(rd**2 + 34**2 * inactive_days))
    g = 1 / math.sqrt(1 + 3 * (q * 80 / math.pi) ** 2)
    expected = 1 / (1 + 10 ** (g * (opponent - rating) / 400))
    precision = 1 / rd**2 + (q * g) ** 2 * expected * (1 - expected)
    return rating + q * g / precision * (bool(success) - expected), max(60, math.sqrt(1 / precision))
