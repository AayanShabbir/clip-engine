import re

# copied from gta-clipper clipper/clean.py (allowed: copy helpers, don't edit there)
BAD = {"fuck", "fucking", "fucked", "shit", "bitch", "ass", "asshole",
       "dick", "pussy", "cunt", "nigga", "nigger", "faggot", "retard"}

SLURS = {"nigga", "nigger", "faggot", "retard", "kike", "spic", "chink", "tranny"}


def mask(text):
    def _sub(m):
        w = m.group(0)
        if w.lower() in BAD:
            return w[0] + "*" + "*" * (len(w) - 1)
        return w
    return re.sub(r"[A-Za-z']+", _sub, text)


def has_slur(text):
    low = re.sub(r"[^a-z']", " ", text.lower())
    return any(w in low.split() or w in low for w in SLURS if " " not in w)
