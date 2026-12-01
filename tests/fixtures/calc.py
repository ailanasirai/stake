def add(a, b):
    return a + b


def is_adult(age):
    return age >= 18


def clamp(value, lo, hi):
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value
