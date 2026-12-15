"""Shared occasion choices for POS and storefront checkout."""

# Shared occasion choices for POS and public checkout. Keep imported event IDs stable.
EVENT_NAMES = {0: "Not chosen", 1: "Anniversary", 2: "Birthday", 3: "Congratulations",
               4: "Get Well", 5: "I'm Sorry", 6: "Love and Romance", 7: "Sympathy and Funeral",
               8: "Thank You", 9: "Graduation", 11: "Thinking Of You", 20: "Holiday", 21: "Other"}
OCCASION_CHOICES = tuple(sorted((name for event_id, name in EVENT_NAMES.items() if event_id), key=str.casefold))
