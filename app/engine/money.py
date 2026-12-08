def percent_of(amount: int, bp: int) -> int:
    """amount * bp / 10000, rounded half up. Integer maths only (bp = basis points)."""
    return (amount * bp + 5000) // 10000
