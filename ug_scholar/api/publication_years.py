def parse_publication_year(value):
    """Return a calendar year, or None when the source hasn't supplied one."""
    if isinstance(value, str):
        value = value.strip()
        if not (0 < len(value) <= 4 and value.isdecimal()):
            return None
        value = int(value)
    if type(value) is int and 1 <= value <= 9999:
        return value
    return None
