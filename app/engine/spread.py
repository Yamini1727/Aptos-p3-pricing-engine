def spread(discount: int, line_amounts: list[int]) -> list[int]:
    """Split `discount` over lines in proportion to their amounts, summing exactly.

    Largest remainder: every line gets floor(discount * amount / total); the units
    left over go one each to the lines with the largest remainders, ties to the
    later line. Requires 0 <= discount <= sum(line_amounts).
    """
    total = sum(line_amounts)
    if not 0 <= discount <= total:
        raise ValueError("discount must be between 0 and the sum of the lines")
    if discount == 0:
        return [0] * len(line_amounts)
    shares = [divmod(discount * amount, total) for amount in line_amounts]
    result = [quotient for quotient, _ in shares]
    left = discount - sum(result)
    by_remainder = sorted(range(len(shares)), key=lambda i: (-shares[i][1], -i))
    for i in by_remainder[:left]:
        result[i] += 1
    return result
