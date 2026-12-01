"""Pure Score wire validation; shared contract with Decision AI #69, no SDK dependency."""
import math

def rounded_score_consistent(score, probabilities):
    """Test feasibility of rounded API numbers without changing their raw values.

    The pinned API returns decimal scores/probabilities. Two-decimal values
    represent intervals of half a displayed unit. Higher precision values get
    their own smaller interval; integer zero/one still have API precision 2.
    Enforce total mass 1 before finding the minimum/maximum feasible mean.
    """
    from decimal import Decimal

    def radius(value):
        digits = max(2, -Decimal(str(value)).as_tuple().exponent)
        return 0.5 * 10 ** -digits

    bounds = {k: (max(0., p - radius(p)), min(1., p + radius(p)))
              for k, p in probabilities.items()}
    mass = math.fsum(lo for lo, hi in bounds.values())
    if mass > 1 + 1e-12 or math.fsum(hi for lo, hi in bounds.values()) < 1 - 1e-12:
        return False

    def extreme(reverse):
        remaining = max(0., 1 - mass)
        mean = math.fsum(k * lo for k, (lo, hi) in bounds.items())
        for k in sorted(bounds, reverse=reverse):
            lo, hi = bounds[k]
            amount = min(remaining, hi - lo)
            mean += k * amount
            remaining -= amount
        return mean

    return (score + radius(score) >= extreme(False) - 1e-12
            and score - radius(score) <= extreme(True) + 1e-12)


