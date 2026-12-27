"""The grade for a share of the points"""

# The least share of the points that is good, and fair
GOOD_SHARE, FAIR_SHARE = 0.85, 0.65


def share_grade(points: float, out_of: float) -> str:
    """ "good", "fair" or "bad" for the share of the points scored"""
    share = points / out_of
    return "good" if share >= GOOD_SHARE else "fair" if share >= FAIR_SHARE else "bad"
