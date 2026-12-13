"""What a tidy holds: the states an item goes through and the limits on a pick."""

MAX_PER_TIDY = 25
MAX_PREVIEW = 200
MAX_READ = 2000  # items read for one preview
PAGE = 100
PLACES_PER_READ = 50  # place ids sent in one request, so the address stays short
OPEN_STATES = ("queued", "suggesting", "ready", "failed", "saving")  # one open tidy per item
KEEP_DAYS = 30  # tidies go this long after their last change
