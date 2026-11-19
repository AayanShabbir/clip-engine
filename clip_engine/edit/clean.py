import re

BAD = {"fuck", "fucking", "fucked", "shit", "bitch", "ass", "asshole",
       "dick", "pussy", "cunt", "nigga", "nigger", "faggot", "retard"}


def mask(text):
    # whole-word only: [A-Za-z]+ matches full tokens, so "assume" survives
    def _sub(m):
        w = m.group(0)
        if w.lower() in BAD:
            return w[0] + "*" * (len(w) - 1)
        return w
    return re.sub(r"[A-Za-z]+", _sub, text)
